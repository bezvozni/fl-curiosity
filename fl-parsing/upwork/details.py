"""Continuously enrich discovered Upwork IDs through the existing HTTP queue."""

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import time

from .. import telemetry
from ..artifacts import run_lock, write_json
from ..model import ParseError
from ..parallel import execute_queue
from ..store import Store
from ..transport import HubTransport, RETRYABLE_CHALLENGES, SolveBudget
from . import parser
from .dom_parser import Catalogue
from .http import project_catalogue
from .polite import RETRYABLE_ROUTE_FAILURES

ROOT = Path(__file__).resolve().parent
DEFAULT_STATE = ROOT / "state/project-details"
DEFAULT_DB = ROOT / "state/new-orders/orders.sqlite"
NOT_FOUND = frozenset({"HTTP 404", "HTTP 410"})
UNAVAILABLE = NOT_FOUND | {parser.JOB_UNAVAILABLE, parser.JOB_PRIVATE}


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
            "SELECT r.id,t.status,t.error,t.ready_at FROM runs r JOIN tasks t ON t.run_id=r.id "
            "WHERE r.platform='upwork' AND r.scope='detail' AND r.mode='live' "
            "AND r.source=? AND t.kind='detail' AND t.url=? ORDER BY r.started_at DESC LIMIT 1",
            (canonical, canonical),
        ).fetchone()
        if previous and previous["error"] in UNAVAILABLE:
            continue
        if previous and previous["status"] in ("blocked", "failed"):
            if previous["error"] not in RETRYABLE_CHALLENGES | RETRYABLE_ROUTE_FAILURES:
                fatal.append(dict(id=identity, status=previous["status"], error=previous["error"]))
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
    return dict(
        source_jobs=source_jobs,
        detailed_jobs=detailed_jobs,
        rich_detail_jobs=rich_detail_jobs,
        pending_jobs=counts.get("pending", 0) + counts.get("running", 0),
        blocked_jobs=counts.get("blocked", 0),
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
    solve_budget=None,
    max_solves=1,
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
        or type(max_solves) is not int
        or max_solves < 0
    ):
        raise ValueError("invalid_detail_collection_limits")
    run_ids, fatal = detail_queue(store)
    budget = solve_budget if solve_budget is not None else SolveBudget(max_solves)

    def make_transport():
        if transport_factory is not None:
            return transport_factory()
        return HubTransport(
            parser.DOMAINS,
            provider=provider,
            solver=solver_factory() if solver_factory else None,
            max_solves=max_solves,
            solve_budget=budget,
        )

    stats = dict(
        requests_this_invocation=0, solves_this_invocation=0, workers=workers, workers_used=0
    )
    # Inspect every unresolved outcome before any admission, including jobs beyond
    # this cycle's bounded batch. A different URL must not hide unknown payment.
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
        stats = execute_queue(
            store,
            parser,
            selected,
            workers=workers,
            transport_factory=make_transport,
            max_requests=max_requests,
            pause=pause,
            phase="details",
            stop_requested=stop_requested,
        )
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
    fatal = fatal or [
        row
        for row in errors
        if row["error"] not in RETRYABLE_CHALLENGES | RETRYABLE_ROUTE_FAILURES
        and row["status"] in ("blocked", "failed")
    ]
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


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db", type=Path, default=DEFAULT_DB)
    cli.add_argument("--state", type=Path, default=DEFAULT_STATE)
    cli.add_argument("--provider", default="opera-eu")
    cli.add_argument("--workers", type=int, default=1)
    cli.add_argument("--max-requests", type=int, default=8)
    cli.add_argument("--pause", type=float, default=2)
    cli.add_argument("--interval", type=float, default=60)
    cli.add_argument("--cycles", type=int)
    cli.add_argument("--solve-challenges", action="store_true")
    cli.add_argument("--max-solves", type=int, default=1000000)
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
        or args.max_solves < 1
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
            catalogue = Catalogue(args.state / "catalogue.sqlite")
            solver_factory = None
            if args.solve_challenges:
                from antibot_bypass import create_solver

                solver_factory = lambda: create_solver("upwork")
            budget = SolveBudget(args.max_solves)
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
                    solver_factory=solver_factory,
                    solve_budget=budget,
                    max_solves=args.max_solves,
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
