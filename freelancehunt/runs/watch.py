"""Continuous discovery and bounded native entity shots, with durable recovery."""

import argparse
import json
import math
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import deepcopy
from pathlib import Path

from ... import telemetry
from ...artifacts import run_lock, write_json
from ...paths import FREELANCEHUNT_DATA, FREELANCEHUNT_V2_DB, FREELANCEHUNT_V2_WATCH
from ...transport import HTTPFailure
from .. import parser
from ..internals.failures import StopRequested, failure_info
from ..internals.http import DOMAINS
from ..internals.polite import PoliteTransport, RequestGate
from ..internals.jobs import WatchStore
from ..plan import capture_complete
from ..internals.pool import shot_pool
from ..urls import entity, public_url

ROOT = FREELANCEHUNT_DATA
HTML_LEASE_SECONDS = 3600


def run(
    *,
    folder=FREELANCEHUNT_V2_WATCH,
    database=FREELANCEHUNT_V2_DB,
    workers=8,
    interval=60,
    pause=1,
    per_ip_pause=5,
    project_refresh=900,
    profile_refresh=86400,
    provider="auto",
    solve_challenges=False,
    stop_requested=None,
):
    if type(workers) is not int or not 1 <= workers <= 256:
        raise ValueError("invalid_worker_count")
    for value, minimum in (
        (interval, 30),
        (pause, 0),
        (per_ip_pause, 0),
        (project_refresh, 60),
        (profile_refresh, 60),
    ):
        if not math.isfinite(value) or value < minimum:
            raise ValueError("invalid_watch_interval")
    folder = Path(folder).resolve()
    stop = threading.Event()
    started = time.time()
    state = {
        "pid": os.getpid(),
        "started_at": started,
        "running": True,
        "workers": workers,
        "solve_challenges": solve_challenges,
        "fatal": False,
        "last_error": None,
        "last_save": None,
        "maintenance_causes": {},
    }
    commit = os.environ.get("FH_SOURCE_COMMIT", "")
    state["source_commit"] = (
        commit if len(commit) == 40 and all(c in "0123456789abcdef" for c in commit) else None
    )
    future = source_task = None
    source_context = source_transport = None
    saved_at = refreshed_at = 0
    active = {}

    with run_lock(folder):
        queue = WatchStore(
            folder, database, project_refresh=project_refresh, profile_refresh=profile_refresh
        )
        queue.recover()
        gate = RequestGate(folder, stop, pause, per_ip_pause)

        def keep_claims():
            for task in tuple(active.values()):
                queue.keep_claim(task)

        def stopping():
            if (folder / "STOP").exists() or (stop_requested is not None and stop_requested()):
                stop.set()
            return stop.is_set()

        def transport_factory(number, selected):
            return PoliteTransport(
                DOMAINS,
                gate,
                provider=selected or provider,
                solve_challenges=solve_challenges,
                ttl_seconds=HTML_LEASE_SECONDS,
                use_session=True,
            )

        def close_source():
            nonlocal source_context, source_transport
            context = source_context
            source_context = source_transport = None
            if context is not None:
                context.__exit__(None, None, None)

        def fetch_source(task):
            nonlocal source_context, source_transport
            if source_context is None:
                source_context = PoliteTransport(parser.DOMAINS, gate, provider=provider)
                source_transport = source_context.__enter__()
            try:
                return source_transport.get(task["url"])
            except BaseException:
                close_source()
                raise

        def count_cause(failure):
            cause = failure.get("maintenance_cause")
            if cause is not None:
                causes = state["maintenance_causes"]
                causes[cause] = causes.get(cause, 0) + 1

        def record_error(task, error):
            failure = failure_info(error, folder, task["attempts"])
            if (
                task["kind"] == "listing"
                and failure["reason"] == "watch_network"
                and failure["http_status"] is None
            ):
                failure["retry_after"] = min(60, failure["retry_after"])
            if failure["reason"] == "watch_stopped":
                with queue.store.db:
                    queue.store.db.execute(
                        "UPDATE tasks SET status='pending',owner=NULL,lease_until=NULL WHERE id=?",
                        (task["id"],),
                    )
            else:
                queue.fail(task, failure)
                count_cause(failure)
                state["last_error"] = {
                    "at": time.time(),
                    "task_id": task["id"],
                    "attempt": task["attempts"],
                    "kind": "source" if task["kind"] == "listing" else entity(task["url"])[0],
                    "url": public_url(task["url"]),
                    **{k: v for k, v in failure.items() if k != "body_path"},
                }

        def complete_source(completed, task):
            body, status = None, 0
            try:
                while not completed.done():
                    keep_claims()
                    time.sleep(0.1)
                queue.keep_claim(task)
                body, status, effective = completed.result()
                queue.finish_discovery(task, body, status, effective)
            except Exception as error:
                if body is not None:
                    error = HTTPFailure(
                        "watch_source_schema", body=body, status_code=status, permanent=True
                    )
                record_error(task, error)
            finally:
                active.pop(task["id"], None)

        def snapshot(force=False):
            nonlocal saved_at
            if force or time.monotonic() - saved_at >= 2:
                state["captcha"] = {"solves_by_day": dict(gate.solves), "cost": None}
                state.update(queue.snapshot(), updated_at=time.time(), uptime=time.time() - started)
                try:
                    write_json(folder / "process.json", state)
                except OSError as error:
                    # A Windows reader may keep this auxiliary status file open.
                    # Retry at the next snapshot instead of discarding accepted
                    # HTTP results while the pool drains after a status failure.
                    # Capture, queue and native-store errors still propagate.
                    if getattr(error, "winerror", None) not in (5, 32, 33):
                        raise
                observation = telemetry.CURRENT.get()
                if observation is not None:
                    observation.snapshot(fh_watch=deepcopy(state))
                saved_at = time.monotonic()

        def tick():
            nonlocal future, source_task, refreshed_at
            stopping()
            keep_claims()
            if future is not None and future.done():
                completed, task = future, source_task
                future = source_task = None
                complete_source(completed, task)
            queue.retry_due()
            if not stop.is_set() and time.monotonic() - refreshed_at >= 60:
                queue.refresh_due()
                refreshed_at = time.monotonic()
            if not stop.is_set() and future is None:
                source_task = queue.discovery_task(interval)
                if source_task:
                    active[source_task["id"]] = source_task
                    future = source_pool.submit(copy_context().run, fetch_source, source_task)
            snapshot()

        def jobs():
            while not stopping():
                tick()
                job = queue.next_job()
                if job is not None and queue.capture_path(job["task"]).exists():
                    try:
                        queue.finish_entity(job)
                    except Exception as error:
                        record_error(job["task"], error)
                    continue
                if job is not None:
                    active[job["task"]["id"]] = job["task"]
                yield job

        try:
            with telemetry.observe("freelancehunt", "fl_curiosity.freelancehunt.watch"):
                with ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="fh-source"
                ) as source_pool:
                    try:
                        with shot_pool(
                            workers=workers,
                            transport_factory=transport_factory,
                            on_raw=queue.archive_raw,
                            recycle_on_error=True,
                            on_tick=tick,
                            on_failure=lambda number, job, error: failure_info(
                                error, folder, job["task"]["attempts"]
                            ),
                        ) as collect:
                            for event in collect(jobs()):
                                job, task = event["job"], event["job"]["task"]
                                queue.keep_claim(task)
                                if "data" in event:
                                    try:
                                        kind = queue.finish_entity(job, event["data"])
                                        state["last_save"] = {
                                            "at": time.time(),
                                            "task_id": task["id"],
                                            "attempt": task["attempts"],
                                            "kind": kind,
                                            "url": public_url(task["url"]),
                                            "complete": capture_complete(kind, event["data"]),
                                        }
                                    except Exception as error:
                                        record_error(task, error)
                                else:
                                    failure = event.get("failure", {"reason": "watch_schema"})
                                    if event.get("cleanup_error"):
                                        failure = {
                                            "reason": "watch_release_unknown",
                                            "blocked": True,
                                        }
                                    elif event.get("failure_observer_error"):
                                        failure = {
                                            "reason": "watch_failure_capture",
                                            "blocked": True,
                                        }
                                    if failure["reason"] == "watch_stopped":
                                        record_error(task, StopRequested())
                                    else:
                                        queue.fail(task, failure)
                                        count_cause(failure)
                                        state["last_error"] = {
                                            "at": time.time(),
                                            "task_id": task["id"],
                                            "attempt": task["attempts"],
                                            "kind": job["kind"],
                                            "url": public_url(task["url"]),
                                            **{
                                                k: v for k, v in failure.items() if k != "body_path"
                                            },
                                        }
                                active.pop(task["id"], None)
                                snapshot(force=True)
                    finally:
                        stop.set()
                        try:
                            if future is not None:
                                complete_source(future, source_task)
                        finally:
                            source_pool.submit(copy_context().run, close_source).result()
                state["running"] = False
                snapshot(force=True)
        except BaseException:
            state.update(running=False, fatal=True)
            snapshot(force=True)
            raise
        finally:
            stop.set()
            queue.close()
    return state


def main(argv=None):
    parser_cli = argparse.ArgumentParser(description=__doc__)
    parser_cli.add_argument("--workers", type=int, default=8)
    parser_cli.add_argument("--folder", type=Path, default=FREELANCEHUNT_V2_WATCH)
    parser_cli.add_argument("--db", type=Path, default=FREELANCEHUNT_V2_DB)
    parser_cli.add_argument("--provider", default="auto")
    parser_cli.add_argument("--interval", type=float, default=60)
    parser_cli.add_argument("--pause", type=float, default=1)
    parser_cli.add_argument("--per-ip-pause", type=float, default=5)
    parser_cli.add_argument("--project-refresh", type=float, default=900)
    parser_cli.add_argument("--profile-refresh", type=float, default=86400)
    parser_cli.add_argument("--solve-challenges", action="store_true")
    args = parser_cli.parse_args(argv)
    result = run(
        folder=args.folder,
        database=args.db,
        workers=args.workers,
        interval=args.interval,
        pause=args.pause,
        per_ip_pause=args.per_ip_pause,
        project_refresh=args.project_refresh,
        profile_refresh=args.profile_refresh,
        provider=args.provider,
        solve_challenges=args.solve_challenges,
        # Set only by deploy.py; the user's STOP is checked separately.
        stop_requested=(args.folder / "DRAIN").exists,
    )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
