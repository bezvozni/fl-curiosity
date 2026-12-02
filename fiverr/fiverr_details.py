"""Fetch a list of gig URLs into immutable observations and a replayable raw archive."""

import argparse
import json
from pathlib import Path
import secrets
import sys
import threading
import time
import uuid

from ..paths import FIVERR_DATA
from . import fiverr_observations as store
from .fiverr_providers import bounded_map, MAX_WORKERS, PROVIDERS, request_page
from .fiverr_search import canonical_fiverr_url, load_provider_credential, scrub_html, write_json

BASE = Path(__file__).parent


# Backward-compatible public name; HTML extraction belongs to the loader.
from .fiverr_gig_loader import extract_json as parse_detail, load_gig
from .parser import parse_gig
from .fiverr_gig_writer import save_gig


from .fiverr_contracts import run_lock, read_json, save_artifact


def collect(
    config,
    directory,
    credential_loader=load_provider_credential,
    requester=request_page,
    sleeper=time.sleep,
):
    directory = Path(directory)
    database = Path(config["database"])
    store.initialize(database)
    with store.connection(database) as db, db:
        sid = store.ensure_source(
            db,
            "gig_url_list",
            store.identity(config["items"]),
            name=f"Список {len(config['items'])} ссылок на гиги",
            metadata={"items": config["items"]},
            provenance_description=config["source_history"],
        )
        store.ensure_run(db, config["run_id"], sid, "details", config)
    lock = threading.Lock()
    stop = threading.Event()
    spent = len(list((directory / "attempts").glob("*.json")))
    credential = None
    credential_lock = threading.Lock()

    def lazy_credential(cfg):
        nonlocal credential
        with credential_lock:
            if credential is None:
                credential = credential_loader(cfg)
        return credential

    def fetch(index, item):
        nonlocal spent
        saved = directory / "items" / f"{index:06d}.json"
        if saved.exists():
            cached = read_json(saved)
            if cached.get("raw_json_file"):
                cached["raw"] = read_json(cached["raw_json_file"])
                cached["payload"] = cached["raw"]["payload"]
            return cached
        for attempt in range(config["attempts"]):
            key = f"{index:06d}-attempt-{attempt:03d}"
            log_path = directory / "attempts" / (key + ".json")
            with lock:
                if stop.is_set():
                    return {"ok": False, "error": "cancelled_after_failure", "index": index}
                if not log_path.exists():
                    if spent >= config["max_requests"]:
                        return {"ok": False, "error": "request_budget_exhausted", "index": index}
                    spent += 1
            log = (
                read_json(log_path)
                if log_path.exists()
                else {
                    "url": item["url"],
                    "index": index,
                    "provider": config["provider"],
                    "started_at": store.utc(),
                    "status": "started",
                    "http_status": None,
                    "credits": None,
                }
            )
            write_json(log_path, log)
            retry = False
            try:
                request_path = directory / "requests" / (key + ".json")
                write_json(
                    request_path,
                    {
                        "item": item,
                        "config": {
                            k: v
                            for k, v in config.items()
                            if k
                            in (
                                "provider",
                                "hub_provider",
                                "timeout",
                                "country",
                                "session_number",
                                "raw_only",
                            )
                        },
                        "acquisition_id": f"detail:{config['run_id']}:{index}:attempt-{attempt}",
                    },
                )
                raw_path = load_gig(
                    request_path,
                    directory / "responses" / "gig.json",
                    credential_loader=lazy_credential,
                    requester=requester,
                )
                raw_result = read_json(raw_path)
                log["http_status"] = raw_result["transport"]["http_status"]
                log["credits"] = raw_result["transport"]["credits"]
                if not raw_result["ok"]:
                    retry = log["http_status"] in (403, 429, 500, 502, 503, 504) or raw_result[
                        "error"
                    ] in ("Timeout", "ReadTimeout", "ConnectTimeout", "ConnectionError")
                    raise ValueError(raw_result["error"])
                payload = raw_result["payload"]
                result = {
                    "ok": True,
                    "index": index,
                    "url": item["url"],
                    "observed_at": raw_result["observed_at"],
                    "provider": config["provider"],
                    "raw_file": raw_result["raw_file"],
                    "payload": payload,
                    "raw": raw_result,
                    "raw_json_file": str(raw_path),
                }
                if payload is not None:
                    result["gig_id"] = payload["general"]["gigId"]
                log["status"] = "success"
                write_json(saved, {k: v for k, v in result.items() if k not in ("payload", "raw")})
            except Exception as exc:
                # Parser messages are fixed codes; network exception strings may contain credentials.
                error = (
                    str(exc)
                    if type(exc) is ValueError and str(exc).replace("_", "").isalnum()
                    else type(exc).__name__
                )
                if isinstance(exc, OSError):
                    retry = True
                if log["http_status"] == 200 and error == "missing_gig_json":
                    retry = True
                log.update(status="failed", error=error)
                result = {"ok": False, "error": error, "index": index, "url": item["url"]}
            log["finished_at"] = store.utc()
            write_json(directory / "attempts" / (key + ".json"), log)
            if result["ok"]:
                return result
            if retry and attempt + 1 < config["attempts"]:
                sleeper(
                    120
                    if log["http_status"] in (403, 429) or log.get("error") == "missing_gig_json"
                    else 5
                )
            else:
                return result
        return result

    results = []
    for result in bounded_map(
        lambda item: fetch(*item), enumerate(config["items"]), workers=config["workers"]
    ):
        if result["ok"]:
            if result["payload"] is not None:
                raw = result.get("raw") or {
                    "schema_version": 1,
                    "kind": "fiverr.gig.raw",
                    "ok": True,
                    "acquisition_id": f"detail:{config['run_id']}:{result['index']}",
                    "url": result["url"],
                    "observed_at": result["observed_at"],
                    "provider": result["provider"],
                    "payload": result["payload"],
                }
                raw_path = save_artifact(directory / "responses" / "gig.json", raw, "raw")
                parsed_path = parse_gig(raw_path, directory / "parsed" / "gig.json")
                receipt_path = save_gig(
                    parsed_path,
                    directory / "saved" / "gig.json",
                    database,
                    source_id=sid,
                    context={
                        "item_index": result["index"],
                        "country_requested": config["country"],
                    },
                    run_id=config["run_id"],
                )
                reference = read_json(receipt_path)
                result = {**result, "observation_id": reference["observation_id"]}
        else:
            stop.set()
        results.append({k: v for k, v in result.items() if k not in ("payload", "raw")})
        print(json.dumps(results[-1], ensure_ascii=False), file=sys.stderr, flush=True)
    attempts = [
        json.loads(f.read_text(encoding="utf-8")) for f in (directory / "attempts").glob("*.json")
    ]
    cost = {
        "requests": len(attempts),
        "known_credits": (
            sum(a["credits"] for a in attempts if a.get("credits") is not None)
            if config["provider"] == "scraperapi"
            else None
        ),
        "cost_complete": bool(attempts) and all(a.get("credits") is not None for a in attempts),
    }
    complete = len(results) == len(config["items"]) and all(r["ok"] for r in results)
    status = {
        "complete": complete,
        "raw_only": bool(config.get("raw_only")),
        "updated_at": store.utc(),
        "items": sorted(results, key=lambda r: r["index"]),
        "cost": cost,
    }
    with store.connection(database) as db, db:
        for log in attempts:
            raw = store.encode(log)
            db.execute(
                "INSERT INTO attempt_events VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING",
                (
                    store.identity(config["run_id"], raw),
                    config["run_id"],
                    str(log["index"]),
                    store.utc(),
                    raw,
                ),
            )
        store.run_event(db, config["run_id"], status)
    write_json(directory / "status.json", status)
    write_json(directory / "cost.json", cost)
    write_json(directory / "results.json", status["items"])
    return status


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("urls", nargs="*")
    ap.add_argument("--input", type=Path)
    ap.add_argument("--resume", type=Path)
    ap.add_argument("--provider", choices=PROVIDERS)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--attempts", type=int, default=1)
    ap.add_argument("--max-requests", type=int)
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument("--country", default="us")
    ap.add_argument("--raw-only", action="store_true")
    ap.add_argument("--database", type=Path, default=store.DEFAULT_DATABASE)
    ap.add_argument("--storage", type=Path, default=FIVERR_DATA / "detail-runs")
    ap.add_argument(
        "--source-history",
        default="Список ссылок передан сборщику деталей для исследования структуры гигов и наполнения базы временных наблюдений. Точная история отбора URL отдельно не указана.",
    )
    args = ap.parse_args()
    if args.resume:
        directory = args.resume.resolve()
        config = json.loads((directory / "config.json").read_text(encoding="utf-8"))
        if args.provider and args.provider != config["provider"]:
            ap.error("Provider cannot change on resume")
    else:
        values = list(args.urls)
        if args.input:
            values += (
                json.loads(args.input.read_text(encoding="utf-8"))
                if args.input.suffix.lower() == ".json"
                else args.input.read_text(encoding="utf-8").splitlines()
            )
        items = []
        for value in values:
            if isinstance(value, str) and not value.strip():
                continue
            raw = value if isinstance(value, str) else value.get("details_url", value.get("url"))
            url = canonical_fiverr_url(raw)
            if not url:
                ap.error("Expected direct Fiverr gig URL")
            items.append(
                {
                    "url": url,
                    **(
                        {"gig_id": value["gig_id"]}
                        if isinstance(value, dict) and value.get("gig_id") is not None
                        else {}
                    ),
                }
            )
        if not items:
            ap.error("Provide URLs or --input")
        if (
            not 1 <= args.workers <= MAX_WORKERS
            or min(args.attempts, args.timeout, args.max_requests or 1) < 1
        ):
            ap.error("Limits must be positive")
        run_id = "details-" + uuid.uuid4().hex
        config = {
            "run_id": run_id,
            "created_at": store.utc(),
            "items": items,
            "provider": args.provider or "hub",
            "workers": args.workers,
            "attempts": args.attempts,
            "max_requests": args.max_requests or len(items) * args.attempts,
            "timeout": args.timeout,
            "country": args.country,
            "session_number": secrets.randbelow(2**31),
            "raw_only": args.raw_only,
            "database": str(args.database.resolve()),
            "source_history": args.source_history,
        }
        directory = (args.storage / run_id).resolve()
        directory.mkdir(parents=True, exist_ok=False)
        write_json(directory / "config.json", config)
    with run_lock(directory):
        status = collect(config, directory)
    print(json.dumps({"run_directory": str(directory), **status}, ensure_ascii=False))
    return 0 if status["complete"] else 2


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(
            "Detail collection failed: "
            + type(exc).__name__
            + ". Saved responses can be replayed.",
            file=sys.stderr,
        )
        raise SystemExit(2)
