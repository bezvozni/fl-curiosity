"""Fiverr search via ScraperAPI or Decodo Site Unblocker. stdout is JSON; progress goes to stderr."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
import argparse
import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import time
from threading import Event
from urllib.parse import urlencode, urljoin, urlsplit
import warnings

warnings.filterwarnings("ignore", category=Warning, module="requests")
import requests
from .. import telemetry
from ..paths import FIVERR_DATA
from .parser import (
    listing_fields,
    canonical_fiverr_url,
    card_displays,
    public_page_metadata,
    media_references,
    PageError,
    parse_page_research,
    required,
    parse_page,
)
from .fiverr_observations import DEFAULT_DATABASE, initialize, persist_run, run_identity
from .fiverr_providers import MAX_WORKERS, PROVIDERS, load_decodo, request_page, secret_values
from ..artifacts import write_json

VERSION = 1
from .parser import SEARCH_PARSER_VERSION as PARSER_VERSION, MINIMAL_FIELDS

BASE = Path(__file__).resolve().parent


def utc():
    return datetime.now(timezone.utc).isoformat()


def scrub_html(html, key):
    # Keep the response for local re-parsing, but remove token/cookie values.
    for value in secret_values(key):
        html = html.replace(value, "[REDACTED]")
    return re.sub(
        r'(?i)(["\x27][^"\x27]*(?:token|cookie|secret|authorization)[^"\x27]*["\x27]\s*:\s*["\x27])[^"\x27]*',
        r"\1[REDACTED]",
        html,
    )


def load_key(opencode=False):
    raise ValueError("legacy_provider_removed_use_hub")


def load_provider_credential(config, opencode=False):
    if config.get("provider", "hub") != "hub":
        raise ValueError("legacy_provider_removed_use_hub")
    return None


def fetch_page(query, page, config, key, run_dir):
    target = "https://www.fiverr.com/search/gigs?" + urlencode({"query": query, "page": page})
    provider = config.get("provider", "hub")
    last = None
    for attempt in range(1, config["attempts"] + 1):
        stop = config.get("_stop_event")
        if stop is not None and stop.is_set():
            return last or {"ok": False, "page": page, "error": "cancelled_after_page_failure"}
        name = f"{page:05d}-{time.time_ns()}"
        record_path = run_dir / "attempts" / (name + ".json")
        record = {
            "page": page,
            "attempt": attempt,
            "started_at": utc(),
            "target_url": target,
            "status": "started",
            "credits": None,
            "provider": provider,
        }
        write_json(record_path, record)
        start = time.monotonic()
        retryable = False
        try:
            response = request_page(target, config, key)
            record["http_status"] = response.status_code
            header = response.headers.get("sa-credit-cost") if provider == "scraperapi" else None
            if provider == "decodo":
                record["provider_remaining"] = response.headers.get("x-decodo-plan-remaining")
            if header is not None:
                try:
                    record["credits"] = float(header)
                except ValueError:
                    pass
            record["bytes"] = len(response.content)
            html = response.text
            record["sha256"] = hashlib.sha256(response.content).hexdigest()
            raw_path = run_dir / "responses" / (name + ".html")
            raw_path.parent.mkdir(parents=True, exist_ok=True)
            raw_path.write_text(scrub_html(html, key), encoding="utf-8")
            record["response_file"] = str(raw_path.relative_to(run_dir))
            if response.status_code != 200:
                retryable = response.status_code in (403, 408, 429, 500, 502, 503, 504)
                raise PageError("http_" + str(response.status_code))
            if config.get("raw_only"):
                record["status"] = "raw_saved"
                last = {"ok": True, "page": page, "raw_file": str(raw_path)}
                break
            parsed = parse_page(html, query, page)
            record["status"] = "success"
            parsed["fetched_at"] = utc()
            parsed["target_url"] = target
            parsed["provider"] = provider
            for row in parsed["gigs"] + parsed.get("supplementary_gigs", []):
                row["fetched_at"] = parsed["fetched_at"]
            write_json(run_dir / "pages" / f"{page:05d}.json", parsed)
            last = {"ok": True, "page": page, "data": parsed}
        except requests.RequestException as exc:
            # Exception strings contain URLs with the key: store only the type.
            record["error"] = type(exc).__name__
            record["status"] = "failed"
            retryable = True
            last = {"ok": False, "page": page, "error": record["error"]}
        except PageError as exc:
            record["error"] = str(exc)
            record["status"] = "failed"
            retryable = retryable or str(exc) == "challenge"
            last = {"ok": False, "page": page, "error": str(exc)}
        finally:
            record["elapsed_seconds"] = round(time.monotonic() - start, 3)
            record["finished_at"] = utc()
            write_json(record_path, record)
        if last["ok"] or not retryable or attempt == config["attempts"]:
            break
        delay = 120 if record.get("error") in ("challenge", "http_403", "http_429") else 5 * attempt
        print(f'Page {page}: {record.get("error")}; retry in {delay}s', file=sys.stderr, flush=True)
        if stop is not None:
            if stop.wait(delay):
                break
        else:
            time.sleep(delay)
    return last


def cost_report(run_dir, usd_per_credit=None):
    attempts = (
        [
            json.loads(p.read_text(encoding="utf-8"))
            for p in sorted((run_dir / "attempts").glob("*.json"))
        ]
        if (run_dir / "attempts").exists()
        else []
    )
    credits = sum(a["credits"] for a in attempts if a.get("credits") is not None)
    unknown = sum(a.get("credits") is None for a in attempts)
    providers = sorted({a.get("provider", "hub") for a in attempts})
    if "decodo" in providers:
        return {
            "known_credits": None,
            "attempts_without_cost": unknown,
            "cost_complete": False,
            "requests": len(attempts),
            "providers": providers,
            "http_200_responses": sum(a.get("http_status") == 200 for a in attempts),
            "usd_per_credit": None,
            "known_cost_usd": None,
            "basis": "Decodo requests are not ScraperAPI credits. Actual debits and remaining quota must be checked in the provider account; HTTP 200 alone does not establish a billed successful extraction.",
        }
    return {
        "known_credits": credits,
        "attempts_without_cost": unknown,
        "cost_complete": unknown == 0,
        "requests": len(attempts),
        "usd_per_credit": usd_per_credit,
        "known_cost_usd": (
            round(credits * usd_per_credit, 6) if usd_per_credit is not None else None
        ),
        "basis": "Sum of sa-credit-cost response headers, including failed and speculative requests. Unknown costs are not counted as zero.",
    }


def read_pages(run_dir):
    result = {}
    for path in sorted((run_dir / "pages").glob("*.json")) if (run_dir / "pages").exists() else []:
        data = json.loads(path.read_text(encoding="utf-8"))
        result[data["page"]] = data
    return result


def boundary(pages):
    """Only a contiguous validated prefix may establish the end of the search."""
    fingerprints = set()
    seen_ids = set()
    no_new = 0
    page = 1
    while page in pages:
        data = pages[page]
        ids = [str(g["gig_id"]) for g in data["gigs"]]
        fingerprint = tuple(ids)
        if ids and fingerprint in fingerprints:
            return page, "repeated_page", False
        fingerprints.add(fingerprint)
        no_new = no_new + 1 if ids and not set(ids) - seen_ids else 0
        seen_ids.update(ids)
        if no_new >= 3:
            return page, "no_new_gigs", False
        if data["has_more"] is False:
            return page, "source_end", True
        page += 1
    return None


def save_outputs(run_dir, config, pages, reason, complete, boundary_page=None, errors=None):
    selected = {
        p: d
        for p, d in pages.items()
        if (config["max_pages"] is None or p <= config["max_pages"])
        and (boundary_page is None or p <= boundary_page)
    }
    rows = [g for p in sorted(selected) for g in selected[p]["gigs"]]
    ids = {str(g["gig_id"]) for g in rows}
    cost = cost_report(run_dir, config.get("usd_per_credit"))
    exported = (
        [{k: g[k] for k in MINIMAL_FIELDS} for g in rows]
        if config.get("field_profile") == "minimal-v1"
        else rows
    )
    write_json(run_dir / ("results.json" if complete else "partial-results.json"), exported)
    supplementary = [g for p in sorted(selected) for g in selected[p].get("supplementary_gigs", [])]
    write_json(run_dir / "supplementary-results.json", supplementary)
    write_json(run_dir / "cost.json", cost)
    totals = sorted(
        {
            d["context"]["num_found"]
            for d in selected.values()
            if isinstance(d["context"].get("num_found"), int)
        }
    )
    status = {
        "schema_version": VERSION,
        "query": config["query"],
        "updated_at": utc(),
        "provider": config.get("provider", "hub"),
        "complete": complete,
        "stop_reason": reason,
        "requested_max_pages": config["max_pages"],
        "end_page": boundary_page,
        "pages_collected": sorted(selected),
        "speculative_pages_excluded": sorted(set(pages) - set(selected)),
        "positions": len(rows),
        "unique_gigs": len(ids),
        "duplicate_positions": len(rows) - len(ids),
        "supplementary_positions": len(supplementary),
        "source_totals_observed": totals,
        "errors": errors or [],
        "warnings": [
            "Dynamic search results are not an atomic snapshot; duplicate positions are retained.",
            "All available listing fields are in source; raw prices are not silently converted.",
            "Source totals do not guarantee that every matching gig is accessible.",
        ],
    }
    if config.get("database"):
        status["database"] = config["database"]
        status["run_id"] = run_identity(run_dir, config)
        status["database_saved"] = True
        try:
            persist_run(config["database"], run_dir, config, pages, status)
        except (sqlite3.Error, OSError, ValueError):
            status.update(complete=False, stop_reason="database_failed", database_saved=False)
            write_json(run_dir / "status.json", status)
            raise
    write_json(run_dir / "status.json", status)
    return exported, status


@telemetry.worker("поиск")
def collect(config, key, run_dir, fetcher=fetch_page):
    pages = read_pages(run_dir)
    errors = []
    save_outputs(run_dir, config, pages, "running", False)
    while True:
        end = boundary(pages)
        if end:
            return save_outputs(run_dir, config, pages, end[1], end[2], end[0], errors)
        limit = config["max_pages"]
        if limit is not None and all(p in pages for p in range(1, limit + 1)):
            return save_outputs(run_dir, config, pages, "user_limit", True, errors=errors)
        ceiling = min(limit or config["safety_pages"], config["safety_pages"])
        missing = [p for p in range(1, ceiling + 1) if p not in pages]
        if not missing:
            return save_outputs(run_dir, config, pages, "safety_page_limit", False, errors=errors)
        batch = missing[:1] if 1 not in pages else missing[: config["workers"]]
        worker_config = {**config, "_stop_event": Event()}
        with ThreadPoolExecutor(max_workers=config["workers"]) as pool:
            pending = {
                pool.submit(fetcher, config["query"], p, worker_config, key, run_dir): p
                for p in batch
            }
            for future in as_completed(pending):
                p = pending[future]
                try:
                    result = future.result()
                except Exception as exc:
                    result = {"ok": False, "page": p, "error": type(exc).__name__}
                if result["ok"]:
                    pages[p] = result["data"]
                    print(f'Page {p}: {len(pages[p]["gigs"])} gigs', file=sys.stderr, flush=True)
                else:
                    errors.append({"page": p, "error": result["error"]})
                    print(f'Page {p}: failed ({result["error"]})', file=sys.stderr, flush=True)
                    worker_config["_stop_event"].set()
                    for other in pending:
                        if not other.done():
                            other.cancel()
                save_outputs(run_dir, config, pages, "running", False, errors=errors)
        if errors:
            return save_outputs(run_dir, config, pages, "page_failed", False, errors=errors)
        end = boundary(pages)
        if end:
            return save_outputs(run_dir, config, pages, end[1], end[2], end[0], errors)
        if errors:
            return save_outputs(run_dir, config, pages, "page_failed", False, errors=errors)


def search_file(input_path, output_path):
    """Search request/config JSON path -> result JSON path; existing collector stays combined."""
    from .fiverr_contracts import read_json, write_json as write_contract, run_lock, absolute_path
    from .fiverr_config import search as validate_search
    import uuid

    request = read_json(input_path)
    directory = Path(
        request.get("run_directory")
        or (absolute_path(output_path).parent / ("search-" + uuid.uuid4().hex))
    )
    directory.mkdir(parents=True, exist_ok=True)
    cfg = {
        "schema_version": VERSION,
        "field_profile": "minimal-v1",
        "raw_only": False,
        "max_pages": 1,
        "provider": "hub",
        "workers": 2,
        "country": "us",
        "session_number": secrets.randbelow(2**31),
        "attempts": 1,
        "timeout": 180,
        "safety_pages": 20,
        "usd_per_credit": None,
        "created_at": utc(),
        "database": str(DEFAULT_DATABASE),
        "run_id": "search-" + uuid.uuid4().hex,
        **request,
    }
    validate_search(cfg)
    initialize(cfg["database"])
    with run_lock(directory):
        config_file = directory / "config.json"
        if config_file.exists():
            saved = read_json(config_file)
            for key in ("query", "provider", "max_pages", "database", "run_id"):
                if request.get(key) is not None and saved.get(key) != request[key]:
                    raise ValueError("search_resume_config_mismatch")
            cfg = saved
            validate_search(cfg)
        else:
            write_contract(config_file, cfg)
        pages = read_pages(directory)
        done = boundary(pages) or (
            cfg["max_pages"] and all(p in pages for p in range(1, cfg["max_pages"] + 1))
        )
        credential = "" if done else load_provider_credential(cfg)
        rows, status = collect(cfg, credential, directory)
    write_contract(
        output_path,
        {
            "schema_version": 1,
            "kind": "fiverr.search.result",
            "ok": status["complete"],
            "results": rows,
            "status": status,
            "run_directory": str(directory.resolve()),
        },
    )
    return absolute_path(output_path)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("query", nargs="?")
    ap.add_argument(
        "--input", type=Path, help="File request contract; requires --output and prints its path."
    )
    ap.add_argument(
        "--provider", choices=PROVIDERS, help="hub; FIVERR_PROVIDER sets the default for new runs."
    )
    ap.add_argument("--max-pages", type=int, help="Omit to continue until validated end of search.")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--country", default="us")
    ap.add_argument("--session-number", type=int)
    ap.add_argument("--attempts", type=int, default=2)
    ap.add_argument("--timeout", type=int, default=180)
    ap.add_argument(
        "--safety-pages", type=int, default=1000, help="Runaway guard; hitting it means incomplete."
    )
    ap.add_argument("--usd-per-credit", type=float)
    ap.add_argument("--storage", type=Path, default=FIVERR_DATA / "search-runs")
    ap.add_argument(
        "--database",
        type=Path,
        help="Shared SQLite catalogue; defaults to data/fiverr/observations.sqlite.",
    )
    ap.add_argument(
        "--resume", type=Path, help="Resume directory, preserving its query and settings."
    )
    ap.add_argument("--output", type=Path, help="Also copy the JSON list to this file.")
    ap.add_argument(
        "--raw-html",
        type=Path,
        help="Debug only: save the complete sanitized HTTP HTML body without parsing gigs.",
    )
    ap.add_argument("--page", type=int, default=1, help="Page for --raw-html only.")
    ap.add_argument(
        "--opencode-key",
        action="store_true",
        help="Use previously supplied local OpenCode credential.",
    )
    args = ap.parse_args()
    if args.input:
        if not args.output:
            ap.error("--input requires --output")
        from .fiverr_contracts import file_cli_error

        try:
            path = search_file(args.input, args.output)
            print(str(path))
            return 0 if json.loads(path.read_text(encoding="utf-8"))["ok"] else 2
        except Exception as exc:
            return file_cli_error("fiverr.search.result", exc, args.output)
    if args.page < 1 or (args.page != 1 and not args.raw_html):
        ap.error("--page is a positive raw-debug page number")
    if args.raw_html and (args.resume or args.output or args.max_pages is not None):
        ap.error("--raw-html cannot be combined with resume/output/max-pages")
    if (
        not 1 <= args.workers <= MAX_WORKERS
        or not 1 <= args.attempts <= 5
        or args.timeout < 1
        or args.safety_pages < 1
    ):
        ap.error("Invalid workers/attempts/timeout/safety-pages")
    if args.max_pages is not None and args.max_pages < 1:
        ap.error("--max-pages must be positive")
    if args.usd_per_credit is not None and args.usd_per_credit < 0:
        ap.error("--usd-per-credit must be nonnegative")
    if not re.fullmatch("[a-zA-Z]{2}", args.country):
        ap.error("--country must be a two-letter code")
    if args.resume:
        run_dir = args.resume.resolve()
        config = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
        if config.get("field_profile") != "minimal-v1" or config.get("raw_only"):
            ap.error(
                "Legacy/research runs are archived; start a new minimal run instead of changing their contract"
            )
        if config.get("schema_version") != VERSION:
            ap.error("Unsupported saved run version")
        if args.query is not None and args.query != config["query"]:
            ap.error("Resume query differs from saved query")
        if args.max_pages is not None and args.max_pages != config["max_pages"]:
            ap.error("Resume uses the saved max-pages; start a new run to change scope")
        if args.provider is not None and args.provider != config.get("provider", "hub"):
            ap.error("Resume keeps its provider; start a new run to switch providers")
    else:
        if not args.query or not args.query.strip():
            ap.error("A nonempty search query is required")
        query = args.query.strip()
        provider = args.provider or os.environ.get("FIVERR_PROVIDER", "hub")
        if provider not in PROVIDERS:
            ap.error("Invalid FIVERR_PROVIDER; use hub")
        if provider == "decodo" and (
            args.usd_per_credit is not None or args.session_number is not None
        ):
            ap.error("--usd-per-credit and --session-number apply only to ScraperAPI")
        config = {
            "schema_version": VERSION,
            "field_profile": "minimal-v1",
            "raw_only": bool(args.raw_html),
            "query": query,
            "max_pages": args.max_pages,
            "provider": provider,
            "workers": args.workers,
            "country": args.country.lower(),
            "session_number": (
                args.session_number if args.session_number is not None else secrets.randbelow(2**31)
            ),
            "attempts": args.attempts,
            "timeout": args.timeout,
            "safety_pages": args.safety_pages,
            "usd_per_credit": args.usd_per_credit,
            "created_at": utc(),
        }
        name = (
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            + "-"
            + hashlib.sha256(query.encode()).hexdigest()[:8]
            + "-"
            + secrets.token_hex(3)
        )
        run_dir = (args.storage / name).resolve()
        run_dir.mkdir(parents=True, exist_ok=False)
        write_json(run_dir / "config.json", config)
    # OS-owned lock survives a crash as a file, but the lock itself is released.
    lock = (run_dir / ".lock").open("a+b")
    lock.seek(0)
    if os.name == "nt":
        import msvcrt

        if (run_dir / ".lock").stat().st_size == 0:
            lock.write(b"0")
            lock.flush()
            lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    print(f"RUN_DIR={run_dir}", file=sys.stderr, flush=True)
    try:
        if args.raw_html:
            result = fetch_page(
                config["query"],
                args.page,
                config,
                load_provider_credential(config, args.opencode_key),
                run_dir,
            )
            status = {
                "raw_saved": result["ok"],
                "search_validated": False,
                "query": config["query"],
                "provider": config.get("provider", "hub"),
                "page": args.page,
                "stop_reason": "raw_only" if result["ok"] else result["error"],
            }
            if result["ok"]:
                args.raw_html.parent.mkdir(parents=True, exist_ok=True)
                args.raw_html.write_bytes(Path(result["raw_file"]).read_bytes())
                status["raw_file"] = str(args.raw_html.resolve())
            write_json(run_dir / "status.json", status)
            write_json(run_dir / "cost.json", cost_report(run_dir, config.get("usd_per_credit")))
            print(json.dumps(status, ensure_ascii=False))
            return 0 if result["ok"] else 2
        config["database"] = str(
            (args.database or Path(config.get("database", DEFAULT_DATABASE))).resolve()
        )
        config["run_id"] = run_identity(run_dir, config)
        initialize(config["database"])  # Fail before spending credits if storage is unavailable.
        write_json(run_dir / "config.json", config)
        pages = read_pages(run_dir)
        limit = config["max_pages"]
        already_done = boundary(pages) or (limit and all(p in pages for p in range(1, limit + 1)))
        key = "" if already_done else load_provider_credential(config, args.opencode_key)
        rows, status = collect(config, key, run_dir)
        if args.output and status["complete"]:
            write_json(args.output, rows)
        output = (
            rows
            if status["complete"]
            else {
                "error": "incomplete_search",
                "reason": status["stop_reason"],
                "errors": status["errors"],
                "run_directory": str(run_dir),
            }
        )
        sys.stdout.write(json.dumps(output, ensure_ascii=False, indent=2) + "\n")
        print(
            json.dumps(
                {
                    "complete": status["complete"],
                    "reason": status["stop_reason"],
                    "positions": len(rows),
                    "cost": cost_report(run_dir, config.get("usd_per_credit")),
                }
            ),
            file=sys.stderr,
        )
        return 0 if status["complete"] else 2
    except KeyboardInterrupt:
        save_outputs(run_dir, config, read_pages(run_dir), "interrupted", False)
        print("Interrupted; use --resume with RUN_DIR.", file=sys.stderr)
        return 130
    finally:
        lock.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        raise SystemExit(main())
    except (ValueError, OSError, sqlite3.Error) as exc:
        # Do not dump credential-bearing exception/traceback contents.
        print(
            "Cannot run search: "
            + type(exc).__name__
            + ". Check database, key, paths and run lock. Saved pages can be replayed with --resume.",
            file=sys.stderr,
        )
        raise SystemExit(2)
