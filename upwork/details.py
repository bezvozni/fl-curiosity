"""Continuously enrich discovered Upwork IDs through the existing HTTP queue."""

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import time

from .. import telemetry
from ..artifacts import run_lock, write_json
from ..model import ParseError
from ..parallel import execute_queue
from ..store import Store
from ..transport import HubTransport, LEASE_OUTCOME_UNKNOWN, RETRYABLE_CHALLENGES, outcome_unknown
from . import parser
from .dom_parser import Catalogue
from .http import project_catalogue
from .polite import RETRYABLE_ADMISSION_FAILURES, RETRYABLE_ROUTE_FAILURES

ROOT = Path(__file__).resolve().parent
from ..paths import UPWORK_DATA, UPWORK_DETAILS_DB, UPWORK_ORDERS_DB

DEFAULT_STATE = UPWORK_DATA / "project-details"
DEFAULT_DB = UPWORK_ORDERS_DB
NOT_FOUND = frozenset({"HTTP 404", "HTTP 410"})
UNAVAILABLE = NOT_FOUND | {parser.JOB_UNAVAILABLE, parser.JOB_PRIVATE}
STORAGE_ERRORS = frozenset(
    {
        "Error",
        "InterfaceError",
        "DatabaseError",
        "DataError",
        "OperationalError",
        "IntegrityError",
        "InternalError",
        "ProgrammingError",
        "NotSupportedError",
        "LostClaim",
    }
)


def retryable_saved_error(reason):
    """Outcomes a completed queue attempt may retry; an unknown paid one too (ADR-0007)."""
    return (
        reason in RETRYABLE_CHALLENGES | RETRYABLE_ROUTE_FAILURES | RETRYABLE_ADMISSION_FAILURES
        or outcome_unknown(reason)
        or reason == "Upwork route cooling down"
        or isinstance(reason, str)
        and re.fullmatch(r"HTTP (?:408|429|5[0-9]{2})", reason) is not None
    )


def retryable_saved_error_sql(column):
    """SQL twin of retryable_saved_error for a queue column: (condition, parameters).

    Lets the scheduler skip outcomes that are never retried (private, closed, 404) inside
    SQLite instead of reading every one of them on each scheduling pass.
    """
    reasons = sorted(
        RETRYABLE_CHALLENGES
        | RETRYABLE_ROUTE_FAILURES
        | RETRYABLE_ADMISSION_FAILURES
        | {"Upwork route cooling down", "HTTP 408", "HTTP 429"}
    )
    condition = (
        f"({column} IN ({','.join('?' for _ in reasons)}) OR {column} GLOB 'HTTP 5[0-9][0-9]' "
        f"OR {column} GLOB 'Solver failed:*' OR {column}=?)"
    )
    return condition, (*reasons, LEASE_OUTCOME_UNKNOWN)


def detail_queue(store, identities=None):
    """Seed actual detail URLs, once per ID; no fabricated source/HTTP observation."""
    clause = ""
    values = ()
    if identities is not None:
        values = tuple(dict.fromkeys(identities))
        if not values:
            return [], []
        clause = " AND record_id IN (" + ",".join("?" for _ in values) + ")"
    records = list(
        store.db.execute(
            "SELECT record_id,url FROM records WHERE platform='upwork' AND kind='job' "
            "AND COALESCE(json_extract(data_json,'$.capture_kind'),'listing')!='detail' "
            + clause
            + " ORDER BY first_seen_at DESC,record_id",
            values,
        )
    )
    run_ids = []
    retries = []
    fatal = []
    for identity, url in records:
        actual, canonical = parser.job_link(url)
        if identity != actual:
            raise ParseError("upwork_detail_source_identity_mismatch")
        previous = store.db.execute(
            "SELECT r.id,t.id AS task_id,t.status,t.error,t.ready_at FROM runs r JOIN tasks t ON t.run_id=r.id "
            "WHERE r.platform='upwork' AND r.scope='detail' AND r.mode='live' "
            "AND r.source=? AND t.kind='detail' AND t.url=? ORDER BY r.started_at DESC LIMIT 1",
            (canonical, canonical),
        ).fetchone()
        if previous and previous["error"] in STORAGE_ERRORS:
            fatal.append(dict(id=identity, status=previous["status"], error=previous["error"]))
            continue
        if previous and previous["error"] in UNAVAILABLE:
            continue
        if previous and previous["status"] in ("blocked", "failed"):
            if not retryable_saved_error(previous["error"]):
                continue
            retries.append((previous["ready_at"], previous["id"]))
            continue
        run_id = store.start(
            "upwork",
            canonical,
            scope="detail",
            kind="detail",
            run_id=previous["id"] if previous else None,
        )
        run_ids.append(run_id)
    return run_ids + [identity for _, identity in sorted(retries)], fatal


def detail_summary(store):
    counts = dict(
        store.db.execute(
            "SELECT t.status,count(*) FROM tasks t JOIN runs r ON r.id=t.run_id "
            "WHERE r.platform='upwork' AND r.scope='detail' AND t.kind='detail' GROUP BY t.status"
        ).fetchall()
    )
    source_jobs, detailed_jobs, rich_detail_jobs = store.db.execute(
        "SELECT count(*),COALESCE(sum(json_extract(data_json,'$.capture_kind')='detail'),0), "
        "COALESCE(sum(json_extract(data_json,'$.capture_kind')='detail' "
        "AND json_type(data_json,'$.data.normalized')='object'),0) "
        "FROM records WHERE platform='upwork' AND kind='job'"
    ).fetchone()
    not_found = store.db.execute(
        "SELECT count(*) FROM tasks t JOIN runs r ON r.id=t.run_id "
        "WHERE r.platform='upwork' AND r.scope='detail' AND t.kind='detail' "
        "AND t.error IN ('HTTP 404','HTTP 410')"
    ).fetchone()[0]
    unavailable = store.db.execute(
        "SELECT count(*) FROM tasks t JOIN runs r ON r.id=t.run_id "
        "WHERE r.platform='upwork' AND r.scope='detail' AND t.kind='detail' AND t.error IN (?,?)",
        (parser.JOB_UNAVAILABLE, parser.JOB_PRIVATE),
    ).fetchone()[0]
    # A private or closed job answers 403 with a full page: an outcome, not a block.
    blocked_unavailable = store.db.execute(
        "SELECT count(*) FROM tasks t JOIN runs r ON r.id=t.run_id "
        "WHERE r.platform='upwork' AND r.scope='detail' AND t.kind='detail' "
        "AND t.status='blocked' AND t.error IN (?,?)",
        (parser.JOB_UNAVAILABLE, parser.JOB_PRIVATE),
    ).fetchone()[0]
    return dict(
        source_jobs=source_jobs,
        detailed_jobs=detailed_jobs,
        rich_detail_jobs=rich_detail_jobs,
        pending_jobs=counts.get("pending", 0) + counts.get("running", 0),
        blocked_jobs=counts.get("blocked", 0) - blocked_unavailable,
        failed_jobs=counts.get("failed", 0),
        not_found_jobs=not_found,
        unavailable_jobs=unavailable,
    )


def collect_details(
    store,
    *,
    provider="opera-eu",
    workers=1,
    max_requests=8,
    pause=2,
    solver_factory=None,
    solve_challenges=False,
    transport_factory=None,
    catalogue=None,
    stop_requested=None,
):
    if (
        type(max_requests) is not int
        or max_requests < 1
        or type(workers) is not int
        or not 1 <= workers <= 64
        or not math.isfinite(pause)
        or pause < 0
    ):
        raise ValueError("invalid_detail_collection_limits")
    run_ids, fatal = detail_queue(store)

    def make_transport():
        if transport_factory is not None:
            return transport_factory()
        return HubTransport(
            parser.DOMAINS,
            provider=provider,
            solver=solver_factory() if solver_factory else None,
            solve_challenges=solve_challenges,
        )

    stats = dict(
        requests_this_invocation=0, solves_this_invocation=0, workers=workers, workers_used=0
    )
    # Persisted task failures remain isolated. Storage/ownership failures must be
    # resolved before this controller admits independent work.
    if run_ids and not fatal:
        selected = run_ids[:max_requests]
        for run_id in selected:
            row = store.db.execute("SELECT source FROM runs WHERE id=?", (run_id,)).fetchone()
            # Reset only the admitted retry batch. Deferred blocked IDs retain
            # their last failure time, so a difficult job cannot starve the queue.
            store.start(
                "upwork",
                row["source"],
                scope="detail",
                kind="detail",
                run_id=run_id,
                retry_failed=True,
            )

        def retain_failure(task, _next_kind):
            row = store.db.execute(
                "SELECT status,error FROM tasks WHERE id=?", (task["id"],)
            ).fetchone()
            if row["error"] in STORAGE_ERRORS:
                fatal.append(dict(row))

        def stopping():
            return bool(fatal) or bool(stop_requested and stop_requested())

        stats = execute_queue(
            store,
            parser,
            selected,
            workers=workers,
            transport_factory=make_transport,
            max_requests=len(selected),
            pause=pause,
            phase="details",
            stop_requested=stopping,
            after_task=retain_failure,
            continue_on_error=True,
        )
        if fatal:
            stats["stop_reason"] = "task_error"
    if catalogue is not None:
        completed = [
            r[0]
            for r in store.db.execute(
                "SELECT DISTINCT r.id FROM runs r JOIN tasks t ON t.run_id=r.id "
                "WHERE r.platform='upwork' AND r.scope='detail' AND t.kind='detail' AND t.status='done'"
            )
        ]
        project_catalogue(store, catalogue, completed)
    # Do not reset errors a second time: this snapshot reports actual cycle results.
    errors = [
        dict(row)
        for row in store.db.execute(
            "SELECT r.source AS url,t.status,t.error FROM tasks t JOIN runs r ON r.id=t.run_id "
            "WHERE r.platform='upwork' AND r.scope='detail' AND t.error IS NOT NULL "
            "AND t.error NOT IN (?,?,?,?) ORDER BY t.id",
            tuple(sorted(UNAVAILABLE)),
        )
    ]
    fatal = fatal or [row for row in errors if row["error"] in STORAGE_ERRORS]
    summary = detail_summary(store)
    result = dict(
        **stats,
        **summary,
        errors=errors[:5],
        fatal=bool(fatal),
        status=(
            "blocked"
            if fatal
            else ("complete" if summary["source_jobs"] == summary["detailed_jobs"] else "pending")
        ),
        source_scope="discovered_upwork_ids",
        full_catalogue_complete=False,
        dynamic_expansion_supported=False,
        database=str(store.path.resolve()),
    )
    telemetry.stage(
        "подробные заказы: цикл завершён",
        **summary,
        source_scope=result["source_scope"],
        enrichment_role="project_details",
    )
    telemetry.progress(result)
    return result


def catalogue_database(state):
    """The production state keeps its results in the earnings root; others keep them local."""
    if Path(state).resolve() == DEFAULT_STATE.resolve():
        return UPWORK_DETAILS_DB
    return Path(state) / "catalogue.sqlite"


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db", type=Path, default=DEFAULT_DB)
    cli.add_argument("--state", type=Path, default=DEFAULT_STATE)
    cli.add_argument("--catalogue", type=Path)
    cli.add_argument("--provider", default="opera-eu")
    cli.add_argument("--workers", type=int, default=1)
    cli.add_argument("--max-requests", type=int, default=8)
    cli.add_argument("--pause", type=float, default=2)
    cli.add_argument("--interval", type=float, default=60)
    cli.add_argument("--cycles", type=int)
    cli.add_argument("--solve-challenges", action="store_true")
    cli.add_argument("--stop-file", type=Path)
    args = cli.parse_args(argv)
    if not args.db.is_file():
        cli.error("existing discovery database required")
    if (
        not 1 <= args.workers <= 64
        or args.max_requests < 1
        or args.pause < 0
        or not math.isfinite(args.pause)
        or not math.isfinite(args.interval)
        or args.interval < 30
        or (args.cycles is not None and args.cycles < 1)
    ):
        cli.error("invalid detail worker limits")
    args.state.mkdir(parents=True, exist_ok=True)
    stop_file = args.stop_file or args.state / "STOP"
    store = None
    catalogue = None
    code = 2
    receipt = dict(
        pid=os.getpid(),
        started_at=datetime.now(timezone.utc).isoformat(),
        database=str(args.db.resolve()),
        stop_file=str(stop_file.resolve()),
        provider=args.provider,
        workers=args.workers,
        role="project_details",
    )
    with run_lock(args.db.parent / (args.db.name + ".details-worker")):
        write_json(args.state / "worker.json", receipt)
        try:
            store = Store(args.db)
            catalogue = Catalogue(args.catalogue or catalogue_database(args.state))
            cycle = 0
            while not stop_file.exists():
                telemetry.stage(
                    "подробные заказы: начало цикла",
                    cycle=cycle + 1,
                    source_scope="discovered_upwork_ids",
                    page_context=None,
                )
                result = collect_details(
                    store,
                    provider=args.provider,
                    workers=args.workers,
                    max_requests=args.max_requests,
                    pause=args.pause,
                    solve_challenges=args.solve_challenges,
                    catalogue=catalogue,
                    stop_requested=stop_file.exists,
                )
                write_json(args.state / "result.json", result)
                print(json.dumps(result, ensure_ascii=False), flush=True)
                cycle += 1
                if result["fatal"]:
                    return 2
                if args.cycles is not None and cycle >= args.cycles:
                    code = 0 if result["status"] == "complete" else 2
                    return code
                deadline = time.monotonic() + args.interval
                with telemetry.waiting("интервал очереди подробных заказов", args.interval):
                    while time.monotonic() < deadline and not stop_file.exists():
                        time.sleep(min(1, max(0, deadline - time.monotonic())))
            code = 0
            return code
        except KeyboardInterrupt:
            code = 130
            return code
        except Exception as error:
            print(json.dumps(dict(status="error", error=type(error).__name__)), flush=True)
            return 2
        finally:
            if catalogue is not None:
                catalogue.db.close()
            if store is not None:
                store.close()
            write_json(
                args.state / "worker.json",
                dict(receipt, exit_code=code, ended_at=datetime.now(timezone.utc).isoformat()),
            )


if __name__ == "__main__":
    raise SystemExit(main())
