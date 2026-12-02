"""Category card collection: file paths in/out, append-only DB, unique-ID target and hard budget."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import json
from pathlib import Path
import sqlite3
import sys
import time
import uuid
from datetime import datetime
from urllib.parse import urlsplit
from bs4 import BeautifulSoup
from ..paths import FIVERR_DATA
from .fiverr_contracts import read_json, write_json, absolute_path, run_lock, utc, file_cli_error
from .parser import category_path, parse_category
from .fiverr_category_transport import fetch, target_url
from .fiverr_providers import MAX_WORKERS
from .fiverr_search import load_provider_credential, PageError
from . import fiverr_observations as store

BASE = Path(__file__).resolve().parent


def validate(config):
    if config.get("schema_version") != 1:
        raise ValueError("unsupported_contract")
    for key, maximum in [
        ("max_requests", 10000),
        ("target_unique", 1000000),
        ("workers", MAX_WORKERS),
        ("max_pages_per_category", 1000),
        ("timeout", 900),
    ]:
        if type(config.get(key)) is not int or not 1 <= config[key] <= maximum:
            raise ValueError("invalid_" + key)
    if config["provider"] not in ("hub", "decodo", "scraperapi"):
        raise ValueError("invalid_provider")
    if not isinstance(config.get("categories"), list) or not config["categories"]:
        raise ValueError("missing_categories")
    paths = [category_path(row["path"]) for row in config["categories"]]
    if len(paths) != len(set(paths)):
        raise ValueError("duplicate_categories")
    if any(row["path"] != path for row, path in zip(config["categories"], paths)):
        raise ValueError("use_normalized_category_paths")
    if not config.get("description"):
        raise ValueError("source_description_required")


def baseline(config, directory):
    """Reuse old links already present in the common DB, without duplicating acquisitions."""
    path = directory / "baseline.json"
    if path.exists():
        return read_json(path)
    cards = {}
    legacy = config.get("baseline_database")
    previous = config.get("baseline_cards")
    if previous:
        prior = read_json(previous)
        if prior.get("kind") != "fiverr.category.cards":
            raise ValueError("invalid_baseline_cards")
        dst = sqlite3.connect(Path(config["database"]).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            for card in prior["results"]:
                gid = str(card["gig_id"])
                if not dst.execute("SELECT 1 FROM gigs WHERE gig_id=? LIMIT 1", (gid,)).fetchone():
                    raise ValueError("baseline_gig_missing_in_database")
                cards[gid] = card
        finally:
            dst.close()
    if legacy:
        src = sqlite3.connect(Path(legacy).resolve().as_uri() + "?mode=ro", uri=True)
        dst = sqlite3.connect(Path(config["database"]).resolve().as_uri() + "?mode=ro", uri=True)
        try:
            for category in config["categories"]:
                for gid, url, title, seller, at in src.execute(
                    """SELECT g.gig_id,g.url,g.title,g.seller_username,l.fetched_at
                  FROM listing_observation l JOIN gig_observation go ON go.observation_id=l.id
                  JOIN gig g ON g.gig_id=go.gig_id WHERE l.category_path=? ORDER BY l.fetched_at""",
                    (category["path"],),
                ):
                    if (
                        not url
                        or not dst.execute(
                            "SELECT 1 FROM gigs WHERE gig_id=? LIMIT 1", (str(gid),)
                        ).fetchone()
                    ):
                        continue
                    card = cards.setdefault(
                        str(gid),
                        {
                            "gig_id": str(gid),
                            "details_url": url,
                            "title": title,
                            "seller_name": seller,
                            "category_paths": [],
                            "observed_at": at,
                            "origin": "legacy_baseline",
                        },
                    )
                    if category["path"] not in card["category_paths"]:
                        card["category_paths"].append(category["path"])
        finally:
            src.close()
            dst.close()
    result = {
        "created_at": utc(),
        "source_database": legacy,
        "source_cards": previous,
        "cards": list(cards.values()),
        "note": "Historical category-listing evidence; IDs checked against common DB; not new acquisitions.",
    }
    write_json(path, result)
    return result


def persist_page(config, category, data, record):
    cid = config["collection_id"]
    path = category["path"]
    run_id = cid + ":category:" + store.identity(path)[:16]
    with store.connection(config["database"]) as db, db:
        sid = store.ensure_source(
            db,
            "category_listing",
            path,
            name=category.get("name", path),
            locator="https://www.fiverr.com" + path,
            provenance_description=config["description"] + " Категория: " + path,
            metadata={"category_path": path},
        )
        store.ensure_run(
            db,
            run_id,
            sid,
            "category",
            {"created_at": config["created_at"], "collection_id": cid, "category_path": path},
        )
        oid, added = store.append_observation(
            db,
            sid,
            "category_page",
            data,
            observed_at=record["started_at"],
            source_url=record["target_url"],
            provider=config["provider"],
            run_id=run_id,
            context={
                "collection_id": cid,
                "category_path": path,
                "page": data["page"],
                "response_file": record["response_file"],
            },
            acquisition_id=f"category:{cid}:{record['slot']}",
        )
        if not added:
            return oid
        db.execute(
            "INSERT INTO search_pages VALUES(?,?,?,?)",
            (oid, run_id, data["page"], int(data["has_more"])),
        )
        catid = store.identity(oid, "listing_category")
        db.execute(
            "INSERT INTO categories VALUES(?,?,?,?,?,?)",
            (
                catid,
                oid,
                None,
                None,
                category.get("name"),
                store.encode(
                    {
                        "path": path,
                        "role": "listing_category",
                        "category_ids": data["category_ids"],
                        "breadcrumbs": data["breadcrumbs"],
                    }
                ),
            ),
        )
        for i, row in enumerate(data["gigs"]):
            rid = store.put_card(db, oid, row, f"category[{i}]")
            db.execute(
                "INSERT INTO gig_categories VALUES(?,?,?,?,?)",
                (store.identity(rid, "listing_category"), oid, rid, catid, "listing_category"),
            )
            db.execute(
                "INSERT INTO search_hits VALUES(?,?,?,?,?,?)",
                (
                    store.identity(rid, "position"),
                    oid,
                    rid,
                    row["position_on_page"],
                    f"listings[{i}]",
                    "category",
                ),
            )
        store.run_event(
            db,
            run_id,
            {"page": data["page"], "cards": len(data["gigs"]), "has_more": data["has_more"]},
        )
    return oid


def collect(config, directory, *, requester=None, credential=None):
    directory = Path(directory)
    store.initialize(config["database"])
    with store.connection(config["database"]) as db, db:
        sid = store.ensure_source(
            db,
            "category_collection",
            config["collection_id"],
            name=config.get("name", config["collection_id"]),
            provenance_description=config["description"],
            metadata={"categories": config["categories"]},
        )
        store.ensure_run(db, config["collection_id"], sid, "category_collection", config)
    initial = baseline(config, directory)
    cards = {r["gig_id"]: dict(r) for r in initial["cards"]}
    states = {
        c["path"]: {
            "next_page": 1,
            "offset": -21,
            "closed": None,
            "pages": 0,
            "positions": 0,
            "new_ids": 0,
            "cooldown_until": 0,
            "signatures": set(),
        }
        for c in config["categories"]
    }
    categories = {c["path"]: c for c in config["categories"]}
    records = []
    error = None
    stop = None

    def consume(record):
        nonlocal error
        cat = record["category_path"]
        state = states[cat]
        if record["state"] == "started":
            raise ValueError("request_status_unknown_no_automatic_retry")

        def failed(reason):
            state["last_failure"] = reason
            state["cooldown_until"] = (
                datetime.fromisoformat(record.get("finished_at") or utc()).timestamp() + 120
            )
            failures = [
                r for r in records if r["category_path"] == cat and r["page"] == record["page"]
            ]
            if len(failures) >= 2:
                state["closed"] = "page_failed_twice"
            return False

        if record["state"] == "failed":
            return failed(record.get("error", "transport_failed"))
        if record.get("http_status") != 200:
            return failed("http_" + str(record.get("http_status")))
        parsed = directory / "pages" / f"{record['slot']:05d}.json"
        if parsed.exists():
            data = read_json(parsed)
        else:
            with gzip.open(record["response_file"], "rt", encoding="utf-8") as f:
                html = f.read()
            if html.lstrip().startswith("{"):
                provider_response = json.loads(html)
                if provider_response.get("status") == "failed":
                    return failed("provider_" + str(provider_response.get("status_code", "failed")))
            # Old catalogue aliases are closed, never silently attributed to the requested category.
            soup = BeautifulSoup(html, "html.parser")
            canonical = soup.find("link", rel="canonical")
            actual = urlsplit(canonical.get("href", "")).path.rstrip("/") if canonical else None
            if actual and actual != cat and actual in categories:
                state.update(closed="redirected_to_selected_category", canonical_category=actual)
                return True
            data = parse_category(html, cat, record["page"])
            write_json(parsed, data)
        persist_page(config, categories[cat], data, record)
        signature = store.identity(sorted(str(r["gig_id"]) for r in data["gigs"]))
        repeated = signature in state["signatures"]
        state["signatures"].add(signature)
        before = len(cards)
        for row in data["gigs"]:
            gid = str(row["gig_id"])
            paths = cards.get(gid, {}).get("category_paths", [])
            if cat not in paths:
                paths = paths + [cat]
            cards[gid] = {
                k: row[k]
                for k in ("details_url", "title", "seller_name", "page", "position_on_page")
            }
            cards[gid].update(
                gig_id=gid,
                category_paths=paths,
                observed_at=record["started_at"],
                origin="category_collection",
            )
        state["pages"] += 1
        state["positions"] += len(data["gigs"])
        state["new_ids"] += len(cards) - before
        state["next_page"] = data["page"] + 1
        state["offset"] = data["next_offset"]
        if repeated:
            state["closed"] = "repeated_page"
        elif not data["has_more"]:
            state["closed"] = "end_of_listing"
        elif data["page"] >= config["max_pages_per_category"]:
            state["closed"] = "page_limit"
        return True

    def report(reason=None):
        remaining = [
            r.get("provider_remaining") for r in records if r.get("provider_remaining") is not None
        ]
        result = {
            "schema_version": 1,
            "kind": "fiverr.categories.result",
            "collection_id": config["collection_id"],
            "database": config["database"],
            "run_directory": str(absolute_path(directory)),
            "target_unique": config["target_unique"],
            "unique_gigs": len(cards),
            "baseline_unique": len(initial["cards"]),
            "new_unique": len(cards) - len(initial["cards"]),
            "requests_reserved": len(records),
            "successful_pages": sum(s["pages"] for s in states.values()),
            "max_requests": config["max_requests"],
            "provider_remaining_last": remaining[-1] if remaining else None,
            "complete": len(cards) >= config["target_unique"],
            "ok": len(cards) >= config["target_unique"],
            "stop_reason": reason,
            "error": error,
            "updated_at": utc(),
            "cards_file": str(absolute_path(directory / "cards.json")),
            "categories": {
                k: {a: b for a, b in v.items() if a != "signatures"} for k, v in states.items()
            },
        }
        write_json(
            directory / "cards.json",
            {
                "schema_version": 1,
                "kind": "fiverr.category.cards",
                "collection_id": config["collection_id"],
                "results": list(cards.values()),
            },
        )
        write_json(directory / "result.json", result)
        with store.connection(config["database"]) as db, db:
            store.run_event(db, config["collection_id"], result)
        return result

    try:
        for path in sorted((directory / "attempts").glob("*.json")):
            record = read_json(path)
            records.append(record)
            if record["category_path"] not in states:
                raise ValueError("reserved_category_not_in_config")
            if record["state"] == "reserved":
                opts = {"offset": states[record["category_path"]]["offset"], **config}
                record = fetch(
                    directory,
                    record["slot"],
                    record["category_path"],
                    record["page"],
                    opts,
                    credential,
                    **({"requester": requester} if requester else {}),
                )
                records[-1] = record
            consume(record)
        report("running")
        while len(cards) < config["target_unique"] and len(records) < config["max_requests"]:
            active = [p for p, s in states.items() if not s["closed"]]
            if not active:
                stop = "categories_exhausted"
                break
            pending = [p for p in active if states[p]["cooldown_until"] <= time.time()]
            if not pending:
                report("cooldown_before_retry")
                time.sleep(
                    min(
                        30, max(0.1, min(states[p]["cooldown_until"] for p in active) - time.time())
                    )
                )
                continue
            # Breadth first: comparable coverage, with requested category priority within each depth.
            pending.sort(key=lambda p: states[p]["next_page"])
            pending = pending[: min(config["workers"], config["max_requests"] - len(records))]
            if credential is None and requester is None:
                credential = load_provider_credential(config)
            batch = []
            for cat in pending:
                state = states[cat]
                slot = len(records) + 1
                record = {
                    "slot": slot,
                    "category_path": cat,
                    "page": state["next_page"],
                    "target_url": target_url(cat, state["next_page"], state["offset"]),
                    "state": "reserved",
                }
                write_json(directory / "attempts" / f"{slot:05d}.json", record)
                records.append(record)
                batch.append((record, {**config, "offset": state["offset"]}))
            with ThreadPoolExecutor(max_workers=config["workers"]) as pool:
                jobs = [
                    pool.submit(
                        fetch,
                        directory,
                        r["slot"],
                        r["category_path"],
                        r["page"],
                        opts,
                        credential,
                        **({"requester": requester} if requester else {}),
                    )
                    for r, opts in batch
                ]
                for job, (reservation, _) in zip(jobs, batch):
                    record = job.result()
                    records[reservation["slot"] - 1] = record
                    if record.get("http_status") in (401, 402, 407):
                        raise ValueError("provider_authorization_or_balance_error")
                    consume(record)
            result = report("running")
            print(
                json.dumps(
                    {
                        k: result[k]
                        for k in (
                            "unique_gigs",
                            "requests_reserved",
                            "successful_pages",
                            "provider_remaining_last",
                        )
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
        stop = stop or (
            "target_reached"
            if len(cards) >= config["target_unique"]
            else "request_budget_exhausted"
        )
    except Exception as exc:
        error = str(exc) if isinstance(exc, (ValueError, PageError)) else type(exc).__name__
        stop = "error"
        # Include every durable reservation, even if a sibling worker failed during this batch.
        records = [read_json(p) for p in sorted((directory / "attempts").glob("*.json"))]
    return report(stop)


def collect_file(input_path, output_path):
    request = read_json(input_path)
    config = {
        "schema_version": 1,
        "collection_id": "categories-" + uuid.uuid4().hex,
        "created_at": utc(),
        "provider": "hub",
        "country": "us",
        "timeout": 180,
        "session_number": 731052,
        "workers": 4,
        "max_pages_per_category": 100,
        "database": str(store.DEFAULT_DATABASE),
        **request,
    }
    validate(config)
    directory = absolute_path(
        config.get("run_directory") or FIVERR_DATA / "category-runs" / config["collection_id"]
    )
    config["run_directory"] = str(directory)
    config["database"] = str(absolute_path(config["database"]))
    with run_lock(directory):
        path = directory / "config.json"
        if path.exists():
            previous = read_json(path)
            for key in request:
                if previous.get(key) != config.get(key):
                    raise ValueError("resume_config_mismatch")
            config = previous
        else:
            write_json(path, config)
        result = collect(config, directory)
    write_json(output_path, result)
    return absolute_path(output_path)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    args = ap.parse_args()
    try:
        # Only the result file path goes to stdout; progress is stderr.
        from contextlib import redirect_stdout

        with redirect_stdout(sys.stderr):
            path = collect_file(args.input, args.output)
        print(str(path))
        return 0 if read_json(path)["complete"] else 2
    except Exception as exc:
        return file_cli_error("fiverr.categories.result", exc, args.output)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
