import argparse
import importlib
import json
from pathlib import Path
import sys
import time
import uuid
from antibot_bypass import CredentialError

from .model import ParseError
from . import telemetry
from .runner import collect
from .store import Store
from .transport import HubTransport, RETRYABLE_CHALLENGES, SolveBudget, validate_url

DEFAULT_DB = Path(__file__).resolve().parent / "state/marketplaces.sqlite"


def output(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Resumable public marketplace collector")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("collect", "monitor", "replay"):
        sub = commands.add_parser(name)
        sub.add_argument("platform", choices=("freelancehunt", "upwork", "fiverr"))
        sub.add_argument("--query", default="")
        sub.add_argument("--url")
        sub.add_argument("--kind", choices=("listing", "detail"), default="listing")
        if name == "replay":
            sub.add_argument("file", type=Path)
        else:
            sub.add_argument("--provider", default="auto")
            sub.add_argument("--max-requests", type=int, default=20)
            sub.add_argument("--pause", type=float, default=1.0)
            sub.add_argument("--fresh", action="store_true")
            sub.add_argument("--retry-failed", action="store_true")
            sub.add_argument("--no-details", action="store_true")
            sub.add_argument("--solve-challenges", action="store_true")
            sub.add_argument("--max-solves", type=int, default=1)
            sub.add_argument("--workers", type=int, default=1)
            sub.add_argument("--stop-file", type=Path, help="Stop after active requests finish")
            if name == "monitor":
                sub.add_argument(
                    "--latest-only",
                    action="store_true",
                    help="Recheck the source page each cycle without following pagination or details",
                )
                sub.add_argument("--interval", type=float, default=300)
                sub.add_argument("--cycles", type=int, help="Stop after this many cycles")
    status = commands.add_parser("status")
    status.add_argument("--limit", type=int, default=10)
    args = parser.parse_args(argv)
    if args.command in ("collect", "monitor"):
        if args.max_requests < 1 or args.pause < 0 or args.max_solves < 1:
            parser.error("max-requests must be positive; pause must be nonnegative")
        if not 1 <= args.workers <= 64:
            parser.error("workers must be between 1 and 64")
        if args.workers > 1 and args.platform != "upwork":
            parser.error("parallel CLI workers are currently supported for Upwork")
        if args.command == "monitor" and (
            args.interval < 30 or (args.cycles is not None and args.cycles < 1)
        ):
            parser.error("monitor interval must be at least 30 seconds; cycles must be positive")
    latest_only = args.command == "monitor" and args.latest_only
    store = Store(args.db)
    try:
        if args.command == "status":
            ids = [
                r[0]
                for r in store.db.execute(
                    "SELECT id FROM runs ORDER BY started_at DESC LIMIT ?", (args.limit,)
                )
            ]
            output({"database": str(args.db.resolve()), "runs": [store.summary(r) for r in ids]})
            return 0
        adapter = importlib.import_module("fl_parsing." + args.platform)
        if args.command == "replay":
            url = args.url or adapter.start_url(args.query)
            validate_url(url, adapter.DOMAINS)
            body = args.file.read_bytes()
            page = adapter.parse(body, url, args.kind)
            run = store.start(adapter.NAME, url, fresh=True, mode="replay", kind=args.kind)
            task = store.claim(run, uuid.uuid4().hex)
            store.finish(task, page, body, follow=False)
            result = store.summary(run)
            result.update(
                fixture=str(args.file.resolve()), network=False, scope="single saved response"
            )
            output(result)
            return 0
        cycle = 0
        remaining_solves = args.max_solves
        while True:
            telemetry.stage(
                "начало цикла",
                cycle=cycle + 1,
                wait=None,
                page_context=None,
                task_id=None,
                task_kind=None,
                attempt=None,
                http_status=None,
                effective_page=None,
                check=None,
                checks=[],
                parsed_records=None,
                discovered_requests=None,
                response_bytes=None,
            )
            if args.command == "monitor" and args.stop_file and args.stop_file.exists():
                output({"status": "stopped", "reason": "stop_file"})
                return 0

            def make_solver():
                if (
                    not args.solve_challenges
                    or not remaining_solves
                    or args.platform == "freelancehunt"
                ):
                    return None
                from antibot_bypass import create_solver

                return create_solver(args.platform)

            solver = make_solver()
            solve_budget = SolveBudget(remaining_solves)

            def make_transport():
                return HubTransport(
                    adapter.DOMAINS,
                    provider=args.provider,
                    solver=make_solver(),
                    max_solves=remaining_solves,
                    solve_budget=solve_budget,
                )

            with HubTransport(
                adapter.DOMAINS, provider=args.provider, solver=solver, max_solves=remaining_solves
            ) as transport:
                result = collect(
                    store,
                    adapter,
                    transport,
                    query=args.query,
                    max_requests=args.max_requests,
                    fresh=latest_only or (args.fresh and cycle == 0),
                    retry_failed=args.retry_failed and cycle == 0,
                    details=args.command != "monitor" and not args.no_details,
                    pause=args.pause,
                    emit=output,
                    source_url=args.url,
                    kind=args.kind,
                    followup_policy=(lambda page, task: []) if latest_only else None,
                    **(
                        dict(workers=args.workers, transport_factory=make_transport)
                        if args.workers > 1
                        else {}
                    ),
                    stop_requested=(lambda: args.stop_file.exists()) if args.stop_file else None,
                )
                remaining_solves -= result.get("solves_this_invocation", transport.solves)
            if latest_only:
                result.update(polling_scope="first_page_only", full_catalogue_complete=False)
            result["database"] = str(args.db.resolve())
            output(result)
            cycle += 1
            if args.command != "monitor" or (args.cycles is not None and cycle >= args.cycles):
                return 0 if result["status"] == "complete" else 2
            if result["status"] in ("failed", "blocked"):
                repeat = (
                    latest_only
                    and args.retry_failed
                    and result["status"] == "blocked"
                    and result.get("errors")
                    and all(error["error"] in RETRYABLE_CHALLENGES for error in result["errors"])
                )
                if not repeat:
                    return 2
            deadline = time.monotonic() + args.interval
            with telemetry.waiting("интервал после закрытия транспорта", args.interval):
                while time.monotonic() < deadline:
                    if args.stop_file and args.stop_file.exists():
                        output({"status": "stopped", "reason": "stop_file"})
                        return 0
                    time.sleep(min(1, max(0, deadline - time.monotonic())))
    except KeyboardInterrupt:
        output(
            {
                "status": "interrupted",
                "resume": "Run the same command; committed records remain saved",
            }
        )
        return 130
    except (ParseError, ValueError, FileNotFoundError, CredentialError) as exc:
        output({"status": "error", "error": str(exc)})
        return 2
    except Exception as exc:
        output({"status": "error", "error": type(exc).__name__})
        return 2
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
