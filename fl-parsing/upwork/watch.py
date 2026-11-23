"""All-category discovery, immediate detail admission and lower-priority backfill."""

import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import queue
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import uuid

from .. import telemetry
from ..artifacts import read_json, run_lock, write_json
from ..model import ParseError
from ..parallel import AdmissionStopped, FetchPool
from ..runner import save_task
from ..store import Store
from ..transport import HTTPFailure, HubMaintenance, RETRYABLE_CHALLENGES, SolveBudget
from . import parser
from .details import DEFAULT_DB, detail_queue, detail_summary, UNAVAILABLE
from .polite import PoliteTransport, RateGate, RETRYABLE_ROUTE_FAILURES

SOURCE = parser.BASE + "/nx/search/jobs/?sort=recency&page=1"
DEFAULT_STATE = Path(__file__).parent / "state/all-orders"


def search_url(params):
    return parser.BASE + "/nx/search/jobs/?" + urlencode(dict(params, sort="recency", page="1"))


def partition_sources(url, metadata):
    """Split an observed capped search using the site's own taxonomy/filter values."""
    params = {
        key: values[0] for key, values in parse_qs(urlsplit(url).query).items() if key != "page"
    }
    groups = metadata.get("categories", [])
    if not params.get("category2_uid") and not params.get("subcategory2_uid"):
        return [search_url({**params, "category2_uid": group["value"]}) for group in groups]
    if not params.get("subcategory2_uid"):
        group = next((g for g in groups if g["value"] == params["category2_uid"]), None)
        params.pop("category2_uid")
        return (
            [
                search_url({**params, "subcategory2_uid": child["value"]})
                for child in group["children"]
            ]
            if group
            else []
        )
    for field in ("t", "contractor_tier"):
        options = metadata.get("split_options", {}).get(field, [])
        if field not in params and options:
            return [search_url({**params, field: value}) for value in options]
    return []


def retryable(error):
    return isinstance(error, HTTPFailure) and (
        str(error) in RETRYABLE_CHALLENGES | RETRYABLE_ROUTE_FAILURES
        or not error.permanent
        and not error.blocked
    )


class Watch:
    """One controller owns SQLite, scheduling and commits; HTTP runs in the pool."""

    def __init__(self, store, state=None, *, minimum_poll=15, maximum_poll=60, clock=time.time):
        self.store, self.clock = store, clock
        self.maintenance_until = 0
        self.minimum_poll, self.maximum_poll = minimum_poll, maximum_poll
        self.state = (
            state
            if state is not None
            else dict(
                version=1,
                source=SOURCE,
                head_run=None,
                head_due=0,
                poll_interval=minimum_poll,
                last_head_ids=[],
                sweep=None,
                partitions={},
                last_head_at=None,
                head_cycles=0,
                details_saved=0,
            )
        )
        if self.state.get("version") != 1 or self.state.get("source") != SOURCE:
            raise ValueError("upwork_watch_state_identity_mismatch")
        _, self.fatal = detail_queue(store)
        # A crash can occur after a transaction but before the JSON checkpoint.
        # Reconcile from the source-of-truth queue, including newly split roots.
        for row in store.db.execute(
            "SELECT id,source FROM runs WHERE platform='upwork' AND scope='global_backfill' AND mode='live' ORDER BY started_at DESC"
        ):
            if row["source"] not in self.state["partitions"]:
                self.state["partitions"][row["source"]] = dict(
                    run=row["id"], status="pending", pages=0, reported_total=None, capped=False
                )
        roots = [self.state.get("head_run")]
        roots += [p["run"] for p in self.state["partitions"].values()]
        if self.state["sweep"]:
            roots.append(self.state["sweep"]["run"])
        for run in filter(None, roots):
            for row in store.db.execute(
                "SELECT id,error FROM tasks WHERE run_id=? AND status IN ('failed','blocked')",
                (run,),
            ):
                if (
                    row["error"] not in RETRYABLE_CHALLENGES | RETRYABLE_ROUTE_FAILURES
                    and row["error"] not in UNAVAILABLE
                    and row["error"] != "Upwork route cooling down"
                    and not str(row["error"]).startswith(("HTTP 429", "HTTP 5"))
                ):
                    self.fatal.append(dict(task_id=row["id"], reason="unresolved_saved_failure"))
        self.sample = None
        self.sampled_at = 0
        self.owner_prefix = uuid.uuid4().hex
        if not self.fatal:
            head = self.state.get("head_run")
            if head and not self.unfinished(head):
                row = store.db.execute(
                    "SELECT t.id,r.fetched_at FROM tasks t JOIN responses r ON r.task_id=t.id WHERE t.run_id=? AND t.status=? ORDER BY t.id LIMIT 1",
                    (head, "done"),
                ).fetchone()
                if row is None:
                    raise ValueError("upwork_watch_head_receipt_missing")
                ids = [
                    r[0]
                    for r in store.db.execute(
                        "SELECT record_id FROM observations WHERE task_id=?", (row["id"],)
                    )
                ]
                self.state.update(
                    head_run=None,
                    last_head_ids=ids,
                    last_head_at=row["fetched_at"],
                    head_due=self.clock(),
                    head_cycles=self.state["head_cycles"] + 1,
                )
            if self.state["sweep"] and not self.unfinished(self.state["sweep"]["run"]):
                self.state["sweep"] = None
            for partition in list(self.state["partitions"].values()):
                if partition["status"] == "pending" and not self.unfinished(partition["run"]):
                    row = store.db.execute(
                        "SELECT t.url,r.body FROM tasks t JOIN responses r ON r.task_id=t.id WHERE t.run_id=? ORDER BY t.id DESC LIMIT 1",
                        (partition["run"],),
                    ).fetchone()
                    if row is None:
                        raise ValueError("upwork_watch_partition_receipt_missing")
                    page = parser.parse(row["body"], row["url"], "listing")
                    metadata = page.records[0].data.get("search_page", {}) if page.records else {}
                    self.finish_partition(partition, row["url"], metadata)

    def unfinished(self, run):
        return self.store.db.execute(
            "SELECT 1 FROM tasks WHERE run_id=? AND status!='done' LIMIT 1", (run,)
        ).fetchone()

    def finish_partition(self, partition, url, metadata):
        if self.unfinished(partition["run"]):
            return
        partition["pages"] = self.store.db.execute(
            "SELECT count(*) FROM tasks WHERE run_id=? AND status='done'", (partition["run"],)
        ).fetchone()[0]
        total = metadata.get("paging", {}).get("total")
        children = (
            partition_sources(url, metadata)
            if total is not None and total > metadata["per_page"] * 500
            else []
        )
        for source in children:
            self.backfill(source)
        partition["status"] = "partitioned" if children else "exhausted"
        partition["reported_total"] = total
        partition["capped"] = bool(
            total is not None
            and total > metadata["paging"]["offset"] + metadata["paging"]["count"]
            and not children
        )

    def create(self, source, scope, fresh=False):
        return self.store.start("upwork", source, scope=scope, fresh=fresh)

    def backfill(self, source):
        partitions = self.state["partitions"]
        if source not in partitions:
            partitions[source] = dict(
                run=self.create(source, "global_backfill"),
                status="pending",
                pages=0,
                reported_total=None,
                capped=False,
            )

    def candidate(self, run, owner, kind="listing"):
        row = self.store.db.execute(
            "SELECT * FROM tasks WHERE run_id=? AND kind=? AND (status IN ('pending','blocked','failed') OR status='running' AND lease_until<=?) "
            "AND ready_at<=? ORDER BY id LIMIT 1",
            (run, kind, self.clock(), self.clock()),
        ).fetchone()
        if row is None:
            return None
        if row["status"] in ("blocked", "failed"):
            if (
                row["error"] not in RETRYABLE_CHALLENGES
                and row["error"] != "Upwork route cooling down"
                and not str(row["error"]).startswith(("HTTP 429", "HTTP 5"))
            ):
                return None
            source, scope = self.store.db.execute(
                "SELECT source,scope FROM runs WHERE id=?", (run,)
            ).fetchone()
            self.store.start(
                "upwork", source, scope=scope, run_id=run, retry_failed=True, kind=kind
            )
        return self.store.claim(run, owner, seconds=900, kinds=(kind,))

    def choose(self, index):
        if self.clock() < self.maintenance_until:
            return None
        owner = self.owner_prefix + ":" + str(index)
        if index == 0:
            if self.state["head_run"] is None:
                if self.clock() < self.state["head_due"]:
                    return None
                self.state["head_run"] = self.create(SOURCE, "global_head", fresh=True)
            task = self.candidate(self.state["head_run"], owner)
            return ("head", task) if task else None
        sweep = self.state["sweep"]
        if index == 1 and sweep is not None:
            task = self.candidate(sweep["run"], owner)
            if task:
                return "catchup", task
        # Unattempted new details precede older retries and historical discovery.
        roots = self.store.db.execute(
            "SELECT r.id FROM runs r JOIN tasks t ON r.id=t.run_id "
            "WHERE r.platform='upwork' AND r.scope='detail' AND r.mode='live' "
            "AND (t.status IN ('pending','blocked','failed') OR t.status='running' AND t.lease_until<=?) AND t.ready_at<=? "
            "ORDER BY (t.attempts>0),r.started_at DESC",
            (self.clock(), self.clock()),
        ).fetchall()
        for row in roots:
            task = self.candidate(row[0], owner, "detail")
            if task:
                return "detail", task
        for partition in self.state["partitions"].values():
            if partition["status"] != "pending":
                continue
            task = self.candidate(partition["run"], owner)
            if task:
                return "backfill", task
        return None

    def accept(self, role, task, acquired, observation=None):
        now = self.clock()
        metadata = {}
        page = acquired.page
        if page is not None and page.records:
            metadata = page.records[0].data.get("search_page", {})
        next_pages = [r for r in page.followups if r.kind == "listing"] if page else []
        ids = [r.id for r in page.records] if page else []
        previous_ids = set(self.state["last_head_ids"])
        new = [
            identity
            for identity in ids
            if not self.store.db.execute(
                "SELECT 1 FROM records WHERE platform='upwork' AND kind='job' AND record_id=?",
                (identity,),
            ).fetchone()
        ]

        def followups(parsed, current):
            if role in ("head", "detail"):
                return []
            if role == "catchup":
                sweep = self.state["sweep"]
                if sweep["overlap"]:
                    return []
                if set(ids) & set(sweep["boundary"]):
                    sweep["overlap"] = True
            if role == "backfill" and metadata:
                total = metadata["paging"]["total"]
                if total > metadata["per_page"] * 500:
                    children = partition_sources(task["url"], metadata)
                    if children:
                        for source in children:
                            self.backfill(source)
                        return []
            return next_pages

        with telemetry.use_observation(observation):
            saved = save_task(self.store, parser, task, acquired, followup_policy=followups)
        if not saved:
            error = acquired.error
            if isinstance(error, HubMaintenance):
                self.maintenance_until = now + error.retry_after_seconds
                return
            if (
                isinstance(error, ParseError)
                and str(error) in UNAVAILABLE
                or isinstance(error, HTTPFailure)
                and str(error) in UNAVAILABLE
            ):
                return
            if retryable(error):
                with self.store.db:
                    self.store.db.execute(
                        "UPDATE tasks SET status='pending',ready_at=max(ready_at,?) WHERE id=?",
                        (now + max(60, self.state["poll_interval"]), task["id"]),
                    )
                return
            self.fatal = [dict(task_id=task["id"], reason=type(error).__name__)]
            return
        if role == "detail":
            self.state["details_saved"] += len(ids)
            return
        _, fatal = detail_queue(self.store, ids)
        if fatal:
            self.fatal = fatal
        if role == "head":
            lags = [
                now - datetime.fromisoformat(record.published_at.replace("Z", "+00:00")).timestamp()
                for record in page.records
                if record.id in new and record.published_at is not None
            ]
            measured = [value for value in lags if value >= 0]
            self.state.update(
                head_run=None,
                last_head_ids=ids,
                last_head_at=now,
                head_cycles=self.state["head_cycles"] + 1,
                new_jobs_last_head=len(new),
                publication_lag_samples=len(measured),
                max_publication_to_detection_seconds=max(measured) if measured else None,
            )
            interval = (
                self.minimum_poll
                if new
                else min(
                    self.maximum_poll, max(self.minimum_poll, self.state["poll_interval"] * 1.25)
                )
            )
            self.state.update(poll_interval=interval, head_due=now + interval)
            if not self.state["partitions"]:
                children = (
                    partition_sources(SOURCE, metadata)
                    if metadata.get("paging", {}).get("total", 0)
                    > metadata.get("per_page", 10) * 500
                    else []
                )
                if children:
                    for source in children:
                        self.backfill(source)
                elif next_pages:
                    self.backfill(next_pages[0].url)
            if self.state["sweep"] is None and next_pages and previous_ids:
                self.state["sweep"] = dict(
                    run=self.create(next_pages[0].url, "global_catchup", fresh=True),
                    boundary=list(previous_ids),
                    overlap=bool(set(ids) & previous_ids),
                )
        elif role == "catchup":
            if not self.store.db.execute(
                "SELECT 1 FROM tasks WHERE run_id=? AND status!='done'", (task["run_id"],)
            ).fetchone():
                self.state["sweep"] = None
        elif role == "backfill":
            partition = next(
                p for p in self.state["partitions"].values() if p["run"] == task["run_id"]
            )
            partition["pages"] += 1
            if metadata:
                partition["reported_total"] = metadata["paging"]["total"]
            self.finish_partition(partition, task["url"], metadata)

    def result(self, force=False):
        now = self.clock()
        if force or self.sample is None or now - self.sampled_at >= 15 or now < self.sampled_at:
            self.sample = detail_summary(self.store)
            unavailable_placeholders = ",".join("?" for _ in UNAVAILABLE)
            self.oldest = self.store.db.execute(
                "SELECT min(first_seen_at) FROM records WHERE platform='upwork' AND kind='job' "
                "AND COALESCE(json_extract(data_json,'$.capture_kind'),'listing')!='detail' "
                "AND url NOT IN (SELECT url FROM tasks WHERE kind='detail' "
                f"AND error IN ({unavailable_placeholders}))",
                tuple(sorted(UNAVAILABLE)),
            ).fetchone()[0]
            self.sampled_at = now
        summary = self.sample
        oldest = self.oldest
        return dict(
            **summary,
            status="blocked" if self.fatal else "pending",
            source_scope="all_categories",
            enrichment_role="global_watch",
            all_categories_started=self.state["head_cycles"] > 0,
            counts_sampled_at=self.sampled_at,
            new_jobs_last_head=self.state.get("new_jobs_last_head"),
            publication_lag_samples=self.state.get("publication_lag_samples", 0),
            max_publication_to_detection_seconds=self.state.get(
                "max_publication_to_detection_seconds"
            ),
            poll_interval_seconds=self.state["poll_interval"],
            head_cycles=self.state["head_cycles"],
            head_age_seconds=(
                None
                if self.state["last_head_at"] is None
                else max(0, self.clock() - self.state["last_head_at"])
            ),
            oldest_detail_wait_seconds=None if oldest is None else max(0, self.clock() - oldest),
            partitions_total=len(self.state["partitions"]),
            capped_partitions=sum(p["capped"] for p in self.state["partitions"].values()),
            full_catalogue_complete=False,
            fatal=bool(self.fatal),
        )


def run_watch(
    store,
    transport_factory,
    *,
    state=None,
    workers=8,
    minimum_poll=15,
    maximum_poll=60,
    max_requests=None,
    stop=None,
    checkpoint=None,
):
    if (
        type(workers) is not int
        or not 2 <= workers <= 64
        or minimum_poll < 0
        or maximum_poll < minimum_poll
    ):
        raise ValueError("invalid_upwork_watch_limits")
    watch = Watch(store, state, minimum_poll=minimum_poll, maximum_poll=maximum_poll)
    stop = stop if stop is not None else threading.Event()
    active = {}
    admitted = 0
    fatal_error = None
    try:
        telemetry.stage("весь Upwork: проверка сохранённого состояния", **watch.result())
        if checkpoint:
            checkpoint(watch.state, watch.result())
        with FetchPool(
            workers, transport_factory, 0, None, stop, halt_on_error=False, recycle_on_error=True
        ) as pool:
            while True:
                if watch.fatal or stop.is_set() or pool.close_errors:
                    stop.set()
                for index in range(workers):
                    if (
                        index in active
                        or stop.is_set()
                        or max_requests is not None
                        and admitted >= max_requests
                    ):
                        continue
                    selected = watch.choose(index)
                    if selected:
                        role, task = selected
                        active[index] = role
                        admitted += 1
                        if checkpoint:
                            checkpoint(watch.state, watch.result())
                        pool.inputs[index].put((parser, task))
                if not active and (
                    stop.is_set() or max_requests is not None and admitted >= max_requests
                ):
                    break
                try:
                    index, task, acquired, observation = pool.results.get(timeout=0.2)
                except queue.Empty:
                    continue
                role = active.pop(index)
                if isinstance(acquired.error, AdmissionStopped):
                    store.release(task["owner"])
                elif acquired.error is not None and not isinstance(acquired.error, Exception):
                    fatal_error = acquired.error
                    stop.set()
                    store.release(task["owner"])
                else:
                    watch.accept(role, task, acquired, observation)
                    if isinstance(acquired.error, HubMaintenance):
                        admitted -= 1
                result = watch.result()
                stage = (
                    "обслуживание VPN Hub: задание отложено"
                    if isinstance(acquired.error, HubMaintenance)
                    else "весь Upwork: результат сохранён"
                )
                telemetry.stage(stage, **result)
                if checkpoint:
                    checkpoint(watch.state, result)
        if fatal_error is not None:
            raise fatal_error
        if pool.close_errors:
            raise pool.close_errors[0]
        result = watch.result(force=True)
        if checkpoint:
            checkpoint(watch.state, result)
        return result
    finally:
        stop.set()
        for index in range(workers):
            store.release(watch.owner_prefix + ":" + str(index))


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db", type=Path, default=DEFAULT_DB)
    cli.add_argument("--state", type=Path, default=DEFAULT_STATE)
    cli.add_argument("--provider", default="auto")
    cli.add_argument("--workers", type=int, default=8)
    cli.add_argument("--poll", type=float, default=15)
    cli.add_argument("--max-poll", type=float, default=60)
    cli.add_argument("--per-ip", type=float, default=15)
    cli.add_argument("--max-requests", type=int)
    cli.add_argument("--solve-challenges", action="store_true")
    cli.add_argument("--max-solves", type=int, default=1000000)
    args = cli.parse_args(argv)
    if (
        not 2 <= args.workers <= 64
        or not all(math.isfinite(v) for v in (args.poll, args.max_poll, args.per_ip))
        or args.poll < 15
        or args.max_poll < args.poll
        or args.per_ip < 15
        or args.max_solves < 1
        or args.max_requests is not None
        and args.max_requests < 1
    ):
        cli.error("invalid watch limits; polling and per-IP pause must be at least 15 seconds")
    args.state.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    solver_factory = None
    if args.solve_challenges:
        from antibot_bypass import create_solver

        solver_factory = lambda: create_solver("upwork")
    budget = SolveBudget(args.max_solves)
    code = 2
    with (
        run_lock(args.db.parent / (args.db.name + ".details-worker")),
        run_lock(args.state / "controller"),
    ):
        receipt = dict(
            pid=os.getpid(),
            started_at=time.time(),
            source=SOURCE,
            workers=args.workers,
            database=str(args.db.resolve()),
            stop_file=str((args.state / "STOP").resolve()),
        )
        write_json(args.state / "worker.json", receipt)
        store = Store(args.db)
        gate = RateGate(stop, path=args.state / "rates.json", per_ip=args.per_ip)

        def factory():
            return PoliteTransport(
                parser.DOMAINS,
                provider=args.provider,
                gate=gate,
                solver=solver_factory() if solver_factory else None,
                max_solves=args.max_solves,
                solve_budget=budget,
            )

        def checkpoint(state, result):
            write_json(args.state / "schedule.json", state)
            write_json(args.state / "result.json", result)

        def stopping():
            while not stop.wait(0.2):
                if (args.state / "STOP").exists():
                    stop.set()

        sentinel = threading.Thread(target=stopping, daemon=True)
        if (args.state / "STOP").exists():
            stop.set()
        sentinel.start()
        try:
            state = (
                read_json(args.state / "schedule.json")
                if (args.state / "schedule.json").exists()
                else None
            )
            result = run_watch(
                store,
                factory,
                state=state,
                workers=args.workers,
                minimum_poll=args.poll,
                maximum_poll=args.max_poll,
                max_requests=args.max_requests,
                stop=stop,
                checkpoint=checkpoint,
            )
            print(json.dumps(result, ensure_ascii=False), flush=True)
            code = 2 if result["fatal"] else 0
            return code
        finally:
            stop.set()
            sentinel.join()
            store.close()
            write_json(
                args.state / "worker.json", dict(receipt, ended_at=time.time(), exit_code=code)
            )


if __name__ == "__main__":
    raise SystemExit(main())
