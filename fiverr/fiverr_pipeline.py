"""Query -> search -> one-gig loader -> pure parser -> collection ID."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
import secrets
import sys
from threading import Event, Lock
import uuid
from ..paths import FIVERR_DATA
from .fiverr_contracts import absolute_path, VERSION, utc, read_json, write_json, emit, cli_error
from .. import telemetry
from . import fiverr_search as search
from . import fiverr_observations as store
from .fiverr_gig_loader import load_gig
from .parser import parse_gig
from .fiverr_gig_writer import save_gig
from ..paths import FIVERR_DATA
from .fiverr_contracts import run_lock
from .fiverr_config import pipeline as validate_pipeline

BASE = Path(__file__).resolve().parent


def execute_search(input_path, output_path):
    config = read_json(input_path)
    directory = Path(output_path).parent / "search"
    cfg = {
        "schema_version": search.VERSION,
        "field_profile": "minimal-v1",
        "raw_only": False,
        "hub_provider": config.get("hub_provider", "auto"),
        "query": config["query"],
        "max_pages": config["max_pages"],
        "provider": config["search_provider"],
        "workers": config["workers"],
        "country": config["country"],
        "session_number": config["session_number"],
        "attempts": 1,
        "timeout": config["timeout"],
        "safety_pages": config["safety_pages"],
        "usd_per_credit": None,
        "created_at": config["created_at"],
        "database": config["database"],
        "run_id": config["run_id"] + ":search",
    }
    cfg["run_directory"] = str(absolute_path(directory))
    request = Path(output_path).parent / "search-config.json"
    write_json(request, cfg)
    return search.search_file(request, output_path)


@telemetry.worker("поиск и карточки")
def _run_pipeline(config, directory, *, searcher=execute_search, loader=load_gig):
    directory = Path(directory)
    database = Path(config["database"])
    store.initialize(database)
    with store.connection(database) as db, db:
        sid = store.ensure_source(db, "search_query", config["query"])
        store.ensure_run(db, config["run_id"], sid, "pipeline", config)
    references = []
    rows = []
    search_status = {}
    error = None
    try:
        search_input = directory / "search-request.json"
        write_json(search_input, config)
        search_output = searcher(search_input, directory / "search-result.json")
        search_result = read_json(search_output)
        rows = search_result["results"]
        search_status = search_result["status"]
        if not search_status["complete"]:
            raise ValueError("incomplete_search")
        selected = rows[: config["max_gigs"]]
        with store.connection(database) as db:
            hits = {
                (page, pos): (hit, oid, gid)
                for hit, oid, gid, page, pos in db.execute(
                    """
              SELECT h.row_id,h.observation_id,h.gig_row_id,p.page,h.position_on_page
              FROM search_hits h JOIN search_pages p USING(observation_id)
              WHERE p.run_id=? AND h.section='search' """,
                    (search_status["run_id"],),
                )
            }
        stopped = Event()
        admission = Lock()

        def load_item(index, row):
            try:
                slot = directory / "items" / f"{index:06d}.json"
                acquisition = f"pipeline:{config['run_id']}:{index}"
                if slot.exists():
                    raw_path = Path(read_json(slot)["raw_file"])
                else:
                    request_path = directory / "requests" / f"{index:06d}.json"
                    write_json(
                        request_path,
                        {
                            "item": row,
                            "config": {
                                "provider": config["detail_provider"],
                                "hub_provider": config.get("hub_provider", "auto"),
                                "country": config["country"],
                                "timeout": config["timeout"],
                                "session_number": config["session_number"],
                            },
                            "acquisition_id": acquisition,
                        },
                    )
                    raw_path = loader(request_path, directory / "raw" / "gig.json")
                    write_json(slot, {"raw_file": str(raw_path)})
                raw = read_json(raw_path)
                if not raw.get("ok"):
                    raise ValueError(raw.get("error") or "loader_failed")
                if raw["acquisition_id"] != acquisition or str(
                    raw["payload"]["general"]["gigId"]
                ) != str(row["gig_id"]):
                    raise ValueError("cached_identity_mismatch")
                return raw_path
            except BaseException:
                with admission:
                    stopped.set()
                raise

        workers = config.get("workers", 1)
        upcoming = iter(enumerate(selected))
        pending = {}
        with ThreadPoolExecutor(max_workers=workers) as pool:

            def submit_next():
                with admission:
                    if stopped.is_set():
                        return False
                    try:
                        index, row = next(upcoming)
                    except StopIteration:
                        return False
                    pending[index] = pool.submit(copy_context().run, load_item, index, row)
                    return True

            for _ in range(workers):
                if not submit_next():
                    break
            try:
                for index, row in enumerate(selected):
                    hit = hits[(row["page"], row["position_on_page"])]
                    raw_path = pending.pop(index).result()
                    # Loading overlaps, while ordered parsing and commits retain the file contract.
                    parsed_path = parse_gig(raw_path, directory / "parsed" / "gig.json")
                    receipt_path = save_gig(
                        parsed_path,
                        directory / "saved" / "gig.json",
                        database,
                        source_id=sid,
                        run_id=config["run_id"],
                        context={
                            "search_run_id": search_status["run_id"],
                            "search_hit_row_id": hit[0],
                            "search_observation_id": hit[1],
                            "search_gig_row_id": hit[2],
                            "query": config["query"],
                            "page": row["page"],
                            "position_on_page": row["position_on_page"],
                        },
                    )
                    reference = {
                        **read_json(receipt_path),
                        "raw_json_file": str(raw_path),
                        "parsed_json_file": str(parsed_path),
                        "receipt_file": str(receipt_path),
                    }
                    references.append(
                        {
                            **reference,
                            "page": row["page"],
                            "position_on_page": row["position_on_page"],
                        }
                    )
                    write_json(directory / "references.json", references)
                    print(
                        f"Gig {index+1}/{len(selected)} saved: {reference['observation_id']}",
                        file=sys.stderr,
                        flush=True,
                    )
                    submit_next()
            finally:
                stopped.set()
                for future in pending.values():
                    future.cancel()
                # The executor drains active loads; each publishes its own durable raw pointer.
    except Exception as exc:
        error = (
            str(exc)
            if type(exc) is ValueError and str(exc).replace("_", "").isalnum()
            else type(exc).__name__
        )
    attempts_by_id = {}
    # A paid response can precede publication of the named artifact or items pointer.
    # Count durable reservations too; absent cost metadata is never zero-cost evidence.
    for path in (directory / "raw" / "transport").glob("*.json"):
        attempt = read_json(path)
        if attempt.get("acquisition_id"):
            current = attempts_by_id.setdefault(
                attempt["acquisition_id"],
                {"acquisition_id": attempt["acquisition_id"], "ok": False},
            )
            if "transport" in attempt:
                current.update(attempt)
    for path in (directory / "raw").glob("*.json"):
        attempt = read_json(path)
        attempts_by_id[attempt["acquisition_id"]] = attempt
    raw_results = list(attempts_by_id.values())
    costs = [r.get("transport", {}).get("credits") for r in raw_results]
    selected_complete = error is None and len(references) == min(len(rows), config["max_gigs"])
    complete = selected_complete and len(references) == len(rows)
    result = {
        "schema_version": 2,
        "kind": "fiverr.pipeline.result",
        "ok": complete,
        "complete": complete,
        "selected_complete": selected_complete,
        "error": error,
        "query": config["query"],
        "database": str(absolute_path(database)),
        "collection_id": config["run_id"],
        "run_directory": str(absolute_path(directory)),
        "search_complete": search_status.get("complete", False),
        "search_end_reason": search_status.get("stop_reason"),
        "search_positions": len(rows),
        "gig_limit": config["max_gigs"],
        "saved_gigs": len(references),
        "media_downloaded": False,
        "detail_cost": {
            "requests_reserved": len(raw_results),
            "known_credits": (
                sum(c for c in costs if c is not None)
                if config["detail_provider"] == "scraperapi"
                else None
            ),
            "cost_complete": bool(costs) and all(c is not None for c in costs),
        },
        "updated_at": utc(),
    }
    with store.connection(database) as db, db:
        for raw in raw_results:
            data = store.encode(
                {
                    "acquisition_id": raw["acquisition_id"],
                    "ok": raw.get("ok", False),
                    "error": raw.get("error"),
                    "transport": raw.get("transport"),
                }
            )
            db.execute(
                "INSERT INTO attempt_events VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING",
                (
                    store.identity(config["run_id"], data),
                    config["run_id"],
                    raw["acquisition_id"],
                    utc(),
                    data,
                ),
            )
        store.run_event(db, config["run_id"], result)
    write_json(directory / "result.json", result)
    return result


def run_pipeline(input_path, output_path):
    request = read_json(input_path)
    if (
        not request.get("query")
        or not isinstance(request.get("max_gigs"), int)
        or request["max_gigs"] < 1
    ):
        raise ValueError("query_and_positive_max_gigs_required")
    run_id = request.get("run_id") or "pipeline-" + uuid.uuid4().hex
    directory = Path(
        request.get("run_directory") or absolute_path(output_path).parent / "pipeline-runs" / run_id
    )
    config = {
        "schema_version": 1,
        "run_id": run_id,
        "created_at": utc(),
        "search_provider": "hub",
        "detail_provider": "hub",
        "max_pages": 1,
        "safety_pages": 20,
        "workers": 2,
        "timeout": 180,
        "country": "us",
        "database": str(store.DEFAULT_DATABASE),
        "session_number": secrets.randbelow(2**31),
        **request,
        "run_directory": str(absolute_path(directory)),
    }
    saved = directory / "config.json"
    validate_pipeline(config)
    with run_lock(directory):
        if saved.exists():
            prior = read_json(saved)
            for key in request:
                if key in prior and request[key] != prior[key]:
                    raise ValueError("pipeline_resume_config_mismatch")
            config = prior
            validate_pipeline(config)
        else:
            write_json(saved, config)
        result = _run_pipeline(config, directory)
    write_json(output_path, result)
    return absolute_path(output_path)


from ..paths import FIVERR_DATA
from .fiverr_contracts import file_cli_error


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("query", nargs="?")
    ap.add_argument("--resume", type=Path)
    ap.add_argument("--input", type=Path)
    ap.add_argument("--search-provider", choices=("hub", "scraperapi", "decodo"), default="hub")
    ap.add_argument("--detail-provider", choices=("hub", "scraperapi", "decodo"), default="hub")
    pages = ap.add_mutually_exclusive_group()
    pages.add_argument("--max-pages", type=int, default=1)
    pages.add_argument("--all-pages", action="store_true")
    ap.add_argument("--max-gigs", type=int)
    ap.add_argument("--safety-pages", type=int, default=20)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--country", default="us")
    ap.add_argument("--database", type=Path, default=store.DEFAULT_DATABASE)
    ap.add_argument("--storage", type=Path, default=FIVERR_DATA / "pipeline-runs")
    ap.add_argument("--output")
    args = ap.parse_args()
    try:
        if args.input:
            if not args.output:
                ap.error("--input requires --output")
            path = run_pipeline(args.input, args.output)
            print(str(path))
            return 0 if read_json(path)["complete"] else 2
        if args.resume:
            directory = args.resume.resolve()
            config = read_json(directory / "config.json")
            if args.query and args.query != config["query"]:
                ap.error("Resume preserves its query")
        else:
            if not args.query or not args.query.strip() or args.max_gigs is None:
                ap.error("Provide query and explicit --max-gigs budget")
            if (
                min(args.max_gigs, args.max_pages, args.safety_pages, args.workers, args.timeout)
                < 1
            ):
                ap.error("Positive limits required")
            config = {
                "schema_version": VERSION,
                "run_id": "pipeline-" + uuid.uuid4().hex,
                "created_at": utc(),
                "query": args.query.strip(),
                "search_provider": args.search_provider,
                "detail_provider": args.detail_provider,
                "max_pages": None if args.all_pages else args.max_pages,
                "max_gigs": args.max_gigs,
                "safety_pages": args.safety_pages,
                "workers": args.workers,
                "timeout": args.timeout,
                "country": args.country,
                "database": str(args.database.resolve()),
                "session_number": secrets.randbelow(2**31),
            }
            directory = args.storage / config["run_id"]
            directory.mkdir(parents=True, exist_ok=False)
            write_json(directory / "config.json", config)
        validate_pipeline(config)
        with run_lock(directory):
            result = _run_pipeline(config, directory)
        output = Path(args.output) if args.output else directory / "result.json"
        write_json(output, result)
        print(str(absolute_path(output)))
        return 0 if result["complete"] else 2
    except Exception as exc:
        return file_cli_error(
            "fiverr.pipeline.result",
            exc,
            args.output or FIVERR_DATA / "pipeline-errors" / "error.json",
        )


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
