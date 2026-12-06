"""All-category discovery, immediate detail admission and lower-priority backfill."""

import argparse
from contextlib import closing
import gzip
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import queue
import sqlite3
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
from ..transport import (
    HTTPFailure,
    HubMaintenance,
    HubLeaseUnavailable,
    RETRYABLE_CHALLENGES,
)
from ..paths import UPWORK_V2_DB
from . import parser
from .db.core import prepare as prepare_results, transaction as results_transaction
from .kinds import job as job_kind
from .kinds import kind_of
from .details import (
    DEFAULT_DB,
    STORAGE_ERRORS,
    UNAVAILABLE,
    detail_queue,
    detail_summary,
    retryable_saved_error,
    retryable_saved_error_sql,
)
from .polite import (
    PoliteTransport,
    RateGate,
    RETRYABLE_ADMISSION_FAILURES,
    RETRYABLE_ROUTE_FAILURES,
)

SOURCE = parser.BASE + "/nx/search/jobs/?sort=recency&page=1"
from ..paths import UPWORK_DATA

DEFAULT_STATE = UPWORK_DATA / "all-orders"
PAGINATION_REVISION = 1
CLAIM_SECONDS = 900
# Windows sharing violations: access denied, file in use, lock violation.
SHARING_ERRORS = (5, 32, 33)
# Detail runs looked at per scheduling pass; the first claimable one wins.
ROOTS_PER_PASS = 64
CLAIM_RENEWAL_MARGIN_SECONDS = 300
UNKNOWN_HUB_ACQUISITION = "Hub lease acquisition outcome unknown"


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


REFRESH_CHECK_SECONDS = 300
LISTING_BODIES = frozenset({"listing"})


def parse_time(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def read_results(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)


def refresh_interval(age, minimum):
    """Seconds between reads of a job page that is `age` seconds old: a quarter of its
    age, so every 15 min in the first hour, hourly at 4 h, every 6 h at a day, then daily.
    Proposals and client activity change mostly in a job's first hours."""
    return max(minimum, min(age / 4, 86400))


def retryable(error):
    return isinstance(error, HTTPFailure) and (
        str(error) in RETRYABLE_CHALLENGES | RETRYABLE_ROUTE_FAILURES | RETRYABLE_ADMISSION_FAILURES
        or not error.permanent
        and not error.blocked
    )


class Watch:
    """One controller owns SQLite, scheduling and commits; HTTP runs in the pool."""

    def __init__(
        self,
        store,
        state=None,
        *,
        minimum_poll=15,
        maximum_poll=60,
        clock=time.time,
        results=None,
        incidents=None,
        refresh_days=7,
        refresh_minimum=900,
    ):
        self.store, self.clock = store, clock
        # A folder for one JSON file per failure that is not retried by itself; the
        # collector goes on and agents debug from these files and the queue's responses.
        self.incidents = None if incidents is None else Path(incidents)
        self.refresh_days, self.refresh_minimum = refresh_days, refresh_minimum
        self._refresh_checked = 0
        self.incident_count = 0
        self.last_incident = None
        # The v2 result database (kinds/); None keeps only the queue archive.
        self.results = results
        self.results_errors = 0
        self.last_results_error = None
        if results is not None:
            prepare_results(results)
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
                pagination_revision=PAGINATION_REVISION,
            )
        )
        if self.state.get("version") != 1 or self.state.get("source") != SOURCE:
            raise ValueError("upwork_watch_state_identity_mismatch")
        quarantine_fatal = self.validate_quarantined_tasks()
        _, self.fatal = detail_queue(store, quarantined_tasks=self.quarantined_task_ids)
        self.fatal.extend(quarantine_fatal)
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
        roots += [sweep["run"] for sweep in self.catchup_sweeps()]
        unresolved_runs = [run for run in filter(None, roots) if self.check_saved_failures(run)]
        self.sample = None
        self.oldest = None
        self.sampled_at = 0
        self._head_started_at = None
        self.owner_prefix = uuid.uuid4().hex
        if not self.fatal:
            for run in unresolved_runs:
                self.leave_listing_unresolved(run)
            if "pagination_revision" not in self.state:
                self.restore_pagination()
            head = self.state.get("head_run")
            if head and not self.unfinished(head):
                row = store.db.execute(
                    "SELECT t.id,r.fetched_at,r.body,r.sha256 FROM tasks t JOIN responses r ON r.task_id=t.id WHERE t.run_id=? AND t.status=? ORDER BY t.id LIMIT 1",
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
                if sha256(row["body"]).hexdigest() != row["sha256"]:
                    raise ValueError("upwork_watch_head_hash_mismatch")
                if self.state["last_head_ids"] and not set(
                    self.state["last_head_ids"]
                ).intersection(ids):
                    page = parser.parse(row["body"], SOURCE, "listing")
                    self.start_catchup(head, ids, page.followups)
                self.state.update(
                    head_run=None,
                    last_head_ids=ids,
                    last_head_at=row["fetched_at"],
                    head_due=self.clock(),
                    head_cycles=self.state["head_cycles"] + 1,
                )
            for sweep in self.catchup_sweeps():
                if not self.unfinished(sweep["run"]):
                    self.discard_sweep(sweep["run"])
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

    def validate_quarantined_tasks(self):
        """Match operator-pinned failures without changing or replaying their tasks."""
        self.quarantined_task_ids = set()
        return self.validate_quarantine("detail", "detail", "detail") + self.validate_quarantine(
            "backfill", "listing", "global_backfill", error=UNKNOWN_HUB_ACQUISITION
        )

    def validate_quarantine(self, lane, kind, scope, *, error=None):
        configured = self.state.get(f"quarantined_{lane}_tasks", [])
        failure = {"reason": f"upwork_quarantined_{lane}_task_mismatch"}
        if not isinstance(configured, list):
            return [failure]
        fields = {"id", "run_id", "status", "error", "attempts", "kind", "platform", "scope"}
        fatal = []
        for pin in configured:
            if (
                not isinstance(pin, dict)
                or set(pin) != fields
                or type(pin["id"]) is not int
                or pin["id"] <= 0
                or not isinstance(pin["run_id"], str)
                or not pin["run_id"]
                or not isinstance(pin["error"], str)
                or (error is not None and pin["error"] != error)
                or type(pin["attempts"]) is not int
                or pin["attempts"] < 0
            ):
                fatal.append(failure)
                continue
            row = self.store.db.execute(
                "SELECT t.id,t.run_id,t.status,t.error,t.attempts,t.kind,r.platform,r.scope "
                "FROM tasks t JOIN runs r ON r.id=t.run_id WHERE t.id=? "
                "AND t.kind=? AND r.platform='upwork' AND r.scope=? AND r.mode='live' "
                "AND t.status IN ('blocked','failed')",
                (pin["id"], kind, scope),
            ).fetchone()
            if row is None or dict(row) != pin:
                fatal.append(failure)
                continue
            self.quarantined_task_ids.add(pin["id"])
        return fatal

    def restore_pagination(self):
        """Recover real next links omitted by the previous pagination selector."""
        resumed = []
        with self.store.db:
            for partition in self.state["partitions"].values():
                if partition["status"] != "exhausted":
                    continue
                row = self.store.db.execute(
                    "SELECT t.url,r.body,r.sha256 FROM tasks t JOIN responses r ON r.task_id=t.id "
                    "WHERE t.run_id=? AND t.kind='listing' AND t.status='done' "
                    "ORDER BY r.fetched_at DESC,t.id DESC LIMIT 1",
                    (partition["run"],),
                ).fetchone()
                if row is None:
                    raise ValueError("upwork_watch_pagination_receipt_missing")
                if sha256(row["body"]).hexdigest() != row["sha256"]:
                    raise ValueError("upwork_watch_pagination_hash_mismatch")
                page = parser.parse(row["body"], row["url"], "listing")
                if not page.complete:
                    raise ParseError("upwork_watch_pagination_incomplete")
                for request in page.followups:
                    if request.kind == "listing":
                        self.store.db.execute(
                            "INSERT OR IGNORE INTO tasks(run_id,url,kind) VALUES(?,?,?)",
                            (partition["run"], request.url, request.kind),
                        )
                if self.store.db.execute(
                    "SELECT 1 FROM tasks WHERE run_id=? AND kind='listing' AND status!='done' LIMIT 1",
                    (partition["run"],),
                ).fetchone():
                    self.store.db.execute(
                        "UPDATE runs SET status='running',updated_at=? WHERE id=?",
                        (self.clock(), partition["run"]),
                    )
                    resumed.append(partition)
        for partition in resumed:
            partition["status"] = "pending"
        self.state["pagination_revision"] = PAGINATION_REVISION

    def check_saved_failures(self, run):
        unresolved = False
        for row in self.store.db.execute(
            "SELECT id,status,error FROM tasks WHERE run_id=? AND error IS NOT NULL",
            (run,),
        ):
            if row["error"] in STORAGE_ERRORS:
                self.fatal.append(dict(task_id=row["id"], reason="unresolved_saved_failure"))
            elif row["status"] in ("blocked", "failed") and (
                row["id"] in self.quarantined_task_ids or not retryable_saved_error(row["error"])
            ):
                unresolved = True
        return unresolved

    def leave_listing_unresolved(self, run):
        # Keep the failed request and its retained response. A later first-page
        # poll is a new run. Pagination cannot advance past an unparsed page.
        if self.state["head_run"] == run:
            self.state["head_run"] = None
            self.state["head_due"] = self.clock() + max(60, self.state["poll_interval"])
            self._head_started_at = None
        self.discard_sweep(run)
        for partition in self.state["partitions"].values():
            if partition["run"] == run:
                partition["status"] = "unresolved"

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

    def catchup_sweeps(self):
        current = [self.state["sweep"]] if self.state["sweep"] else []
        return current + self.state.get("deferred_sweeps", [])

    def discard_sweep(self, run):
        retained = [sweep for sweep in self.catchup_sweeps() if sweep["run"] != run]
        self.state["sweep"] = retained[0] if retained else None
        self.state["deferred_sweeps"] = retained[1:]

    def start_catchup(self, head_run, ids, followups):
        previous_ids = self.state["last_head_ids"]
        next_pages = [request for request in followups if request.kind == "listing"]
        if not next_pages or not previous_ids or set(previous_ids).intersection(ids):
            return
        # A committed head identifies one window even if JSON publication fails.
        scope = "global_catchup:" + head_run
        source = next_pages[0].url
        previous = self.store.db.execute(
            "SELECT id FROM runs WHERE platform='upwork' AND source=? AND mode='live' "
            "AND scope=? ORDER BY started_at DESC LIMIT 1",
            (source, scope),
        ).fetchone()
        run = previous["id"] if previous else self.store.start("upwork", source, scope=scope)
        if any(sweep["run"] == run for sweep in self.catchup_sweeps()):
            return
        if self.check_saved_failures(run) or self.fatal or not self.unfinished(run):
            return
        if self.state["sweep"]:
            self.state.setdefault("deferred_sweeps", []).insert(0, self.state["sweep"])
        self.state["sweep"] = dict(run=run, boundary=list(previous_ids), overlap=False)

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
        if row is None or row["id"] in self.quarantined_task_ids:
            return None
        if row["status"] in ("blocked", "failed"):
            if not retryable_saved_error(row["error"]):
                return None
            with self.store.db:
                self.store.db.execute(
                    "UPDATE tasks SET status='pending' WHERE id=? AND status IN ('blocked','failed')",
                    (row["id"],),
                )
                self.store.db.execute(
                    "UPDATE runs SET status='running',updated_at=? WHERE id=?",
                    (self.clock(), run),
                )
        return self.store.claim(run, owner, seconds=CLAIM_SECONDS, kinds=(kind,))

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
            if task:
                self._head_started_at = self.clock()
            return ("head", task) if task else None
        if index == 1:
            for sweep in self.catchup_sweeps():
                task = self.candidate(sweep["run"], owner)
                if task:
                    return "catchup", task
        # Unattempted new details precede older retries and historical discovery.
        # A local IP refusal did not reach the target; retain its freshness
        # without rewriting the durable attempt count.
        # Saved outcomes that are never retried (private, closed, 404) stay out in SQL:
        # the watch asks this on every pass, and reading each of them every time stalls it.
        retryable, reasons = retryable_saved_error_sql("error")
        skipped = sorted(self.quarantined_task_ids)
        # Three branches, so that each one seeks the task_ready index instead of reading
        # every detail task the queue has ever held.
        roots = self.store.db.execute(
            "SELECT r.id FROM ("
            "SELECT id,run_id,attempts,error FROM tasks "
            "WHERE kind='detail' AND status='pending' AND ready_at<=? "
            "UNION ALL SELECT id,run_id,attempts,error FROM tasks "
            f"WHERE kind='detail' AND status IN ('blocked','failed') AND {retryable} "
            "AND ready_at<=? "
            "UNION ALL SELECT id,run_id,attempts,error FROM tasks "
            "WHERE kind='detail' AND status='running' AND lease_until<=? AND ready_at<=?"
            ") t CROSS JOIN runs r ON r.id=t.run_id "
            "WHERE r.platform='upwork' AND r.scope='detail' AND r.mode='live' "
            f"AND t.id NOT IN ({','.join('?' for _ in skipped)}) "
            "ORDER BY (t.attempts>0 AND COALESCE(t.error,'')!=?),r.started_at DESC "
            "LIMIT ?",
            (
                self.clock(),
                *reasons,
                self.clock(),
                self.clock(),
                self.clock(),
                *skipped,
                "Upwork route cooling down",
                ROOTS_PER_PASS,
            ),
        ).fetchall()
        for row in roots:
            task = self.candidate(row[0], owner, "detail")
            if task:
                return "detail", task
        self.schedule_refreshes()
        for row in self.store.db.execute(
            "SELECT DISTINCT t.run_id FROM tasks t CROSS JOIN runs r ON r.id=t.run_id "
            "WHERE t.kind='detail' AND t.status='pending' AND t.ready_at<=? "
            "AND r.platform='upwork' AND r.scope='detail_refresh' AND r.mode='live' "
            "ORDER BY r.started_at",
            (self.clock(),),
        ).fetchall():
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

    def schedule_refreshes(self):
        """Queue a new version of each young job page when its age says it is due.

        A job is re-read at a quarter of its age (at least --refresh-min, at most a day)
        until it is --refresh-days old or Upwork says it is gone. Each read adds a version
        of the page; the journal in the v2 database keeps it only when it changed.
        """
        now = self.clock()
        if not self.refresh_days or now - self._refresh_checked < REFRESH_CHECK_SECONDS:
            return
        self._refresh_checked = now
        if self.results is None or not Path(self.results).exists():
            return
        # The schedule comes from the v2 database (indexed by publication time), never from
        # the queue: scanning the 33 GB queue every 5 minutes stalled collection (06.12).
        since = datetime.fromtimestamp(now - self.refresh_days * 86400, timezone.utc)
        with closing(read_results(self.results)) as db:
            rows = db.execute(
                "SELECT url,published_at,detail_observed_at FROM jobs "
                "WHERE published_at >= ? AND detail_observed_at IS NOT NULL "
                "AND availability='available'",
                (since.strftime("%Y-%m-%dT%H:%M:%S"),),
            ).fetchall()
        for url, published, observed in rows:
            try:
                age = now - parse_time(published)
                fetched = parse_time(observed)
            except (AttributeError, TypeError, ValueError):
                continue
            if age > self.refresh_days * 86400:
                continue
            if now - fetched < refresh_interval(age, self.refresh_minimum):
                continue
            if self.store.db.execute(
                "SELECT 1 FROM tasks WHERE url=? AND kind='detail' AND status!='done' LIMIT 1",
                (url,),
            ).fetchone():
                continue  # A new read is queued or a failure waits; never two at once.
            self.store.start("upwork", url, fresh=True, kind="detail", scope="detail_refresh")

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
                sweep = next(
                    sweep for sweep in self.catchup_sweeps() if sweep["run"] == task["run_id"]
                )
                if sweep["overlap"] or set(ids) & set(sweep["boundary"]):
                    sweep["overlap"] = True
                    return []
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
        if saved or str(acquired.error) in job_kind.GONE:
            self.write_results(task, acquired, now)
        if not saved:
            error = acquired.error
            if isinstance(error, HubMaintenance):
                if not isinstance(error, HubLeaseUnavailable):
                    self.maintenance_until = now + error.retry_after_seconds
                return
            if retryable(error):
                with self.store.db:
                    self.store.db.execute(
                        "UPDATE tasks SET status='pending',ready_at=max(ready_at,?) WHERE id=?",
                        (now + max(60, self.state["poll_interval"]), task["id"]),
                    )
                return
            if error is None:
                # The page arrived but the queue could not commit it: a storage fault,
                # not a site or solver problem. Stop before the next commit fails too.
                self.fatal = [dict(task_id=task["id"], reason="queue_commit_failed")]
                return
            # An unsolved CAPTCHA, a protection page, an unknown solver outcome or an
            # unexpected error is recorded for debugging; collection goes on. The task
            # keeps its failed state and the queue keeps the response it got.
            self.record_incident(role, task, acquired, now)
            if role != "detail":
                self.leave_listing_unresolved(task["run_id"])
            return
        if role == "detail":
            self.state["details_saved"] += len(ids)
            return
        quarantine_fatal = self.validate_quarantined_tasks()
        _, fatal = detail_queue(self.store, ids, quarantined_tasks=self.quarantined_task_ids)
        fatal.extend(quarantine_fatal)
        if fatal:
            self.fatal = fatal
        if role == "head":
            lags = [
                now - datetime.fromisoformat(record.published_at.replace("Z", "+00:00")).timestamp()
                for record in page.records
                if record.id in new and record.published_at is not None
            ]
            measured = [value for value in lags if value >= 0]
            interval = self.state["poll_interval"]
            capacity = metadata.get("per_page", 10)
            full_replacement = bool(
                previous_ids and not previous_ids.intersection(ids) and len(ids) >= capacity
            )
            previous_at = self.state["last_head_at"]
            if previous_at is not None and now > previous_at:
                observed_rate = len(set(ids) - previous_ids) / (now - previous_at)
                previous_rate = self.state.get("head_arrival_rate_per_second")
                rate = (
                    observed_rate if previous_rate is None else (previous_rate + observed_rate) / 2
                )
                if full_replacement:
                    # A lost full window supplies only a lower bound on arrivals.
                    rate = max(rate, observed_rate, previous_rate or 0)
                request_seconds = (
                    0 if self._head_started_at is None else max(0, now - self._head_started_at)
                )
                desired = capacity * 0.6 / rate - request_seconds if rate > 0 else self.maximum_poll
                interval = min(desired, interval * 1.25)
                self.state["head_arrival_rate_per_second"] = rate
            if full_replacement:
                interval = min(interval, self.state["poll_interval"] / 2)
            interval = max(self.minimum_poll, min(self.maximum_poll, interval))
            self._head_started_at = None
            self.start_catchup(task["run_id"], ids, next_pages)
            self.state.update(
                head_run=None,
                last_head_ids=ids,
                last_head_at=now,
                head_cycles=self.state["head_cycles"] + 1,
                new_jobs_last_head=len(new),
                publication_lag_samples=len(measured),
                max_publication_to_detection_seconds=max(measured) if measured else None,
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
        elif role == "catchup":
            if not self.store.db.execute(
                "SELECT 1 FROM tasks WHERE run_id=? AND status!='done'", (task["run_id"],)
            ).fetchone():
                self.discard_sweep(task["run_id"])
        elif role == "backfill":
            partition = next(
                p for p in self.state["partitions"].values() if p["run"] == task["run_id"]
            )
            partition["pages"] += 1
            if metadata:
                partition["reported_total"] = metadata["paging"]["total"]
            self.finish_partition(partition, task["url"], metadata)

    def record_incident(self, role, task, acquired, now, error=None):
        error = acquired.error if error is None else error
        known = isinstance(error, (HTTPFailure, ParseError))
        body = acquired.body if acquired.body is not None else getattr(error, "body", None)
        incident = dict(
            at=now,
            role=role,
            task_id=task["id"],
            run_id=task["run_id"],
            url=task["url"],
            task_kind=task["kind"],
            attempt=task["attempts"],
            error_type=type(error).__name__,
            # Fixed reasons of known failures only: other exception text can hold a
            # proxy URL with lease credentials.
            reason=str(error)[:500] if known else None,
            http_status=getattr(error, "status_code", None) or acquired.status or None,
            blocked=getattr(error, "blocked", None),
            permanent=getattr(error, "permanent", None),
            body_sha256=sha256(body).hexdigest() if isinstance(body, bytes) else None,
            body_bytes=len(body) if isinstance(body, bytes) else None,
            body_file=None,
            continued=True,
        )
        # The page itself, so the parser can be fixed from it: the queue keeps no job pages.
        # Private and closed jobs are understood outcomes and need no copy.
        keep_body = isinstance(body, bytes) and body and incident["reason"] not in job_kind.GONE
        self.incident_count += 1
        self.last_incident = {k: incident[k] for k in ("at", "task_id", "error_type", "reason")}
        if self.incidents is None:
            return
        try:
            name = f"{int(now)}-{task['id']}-{task['attempts']}"
            if keep_body:
                self.incidents.mkdir(parents=True, exist_ok=True)
                (self.incidents / f"{name}.body.gz").write_bytes(gzip.compress(body))
                incident["body_file"] = f"{name}.body.gz"
            write_json(self.incidents / f"{name}.json", incident)
        except OSError:
            pass  # The queue row remains; a lost debug file stops nothing.

    def write_results(self, task, acquired, now):
        """Save the page into the v2 database after the queue committed it.

        A failed write is counted and recorded as an incident with the page itself, because
        the queue keeps no job pages to rebuild from.
        """
        if self.results is None or acquired.body is None:
            return
        kind = kind_of(task["url"], task["kind"])
        if kind is None:
            return
        observed = datetime.fromtimestamp(now, timezone.utc).isoformat()
        try:
            data = kind.parse(acquired.body, task["url"])
            with results_transaction(self.results) as db:
                kind.save(db, data, observed)
        except Exception as error:
            self.results_errors += 1
            self.last_results_error = dict(
                at=now, task_id=task["id"], kind=kind.kind, error=type(error).__name__
            )
            self.record_incident("results", task, acquired, now, error=error)

    def result(self, force=False):
        """Cheap schedule state on every call; database totals only when forced.

        The totals scan every stored job document. The monitor reads progress from
        step telemetry, so the scheduling loop no longer recomputes them per result.
        """
        now = self.clock()
        if force:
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
        summary = self.sample or {}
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
            results_database=None if self.results is None else str(self.results),
            results_errors=self.results_errors,
            incidents=self.incident_count,
            last_incident=self.last_incident,
            last_results_error=self.last_results_error,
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
    results=None,
    incidents=None,
    refresh_days=7,
):
    if (
        type(workers) is not int
        or not 2 <= workers <= 64
        or minimum_poll < 0
        or maximum_poll < minimum_poll
    ):
        raise ValueError("invalid_upwork_watch_limits")
    watch = Watch(
        store,
        state,
        minimum_poll=minimum_poll,
        maximum_poll=maximum_poll,
        results=results,
        incidents=incidents,
        refresh_days=refresh_days,
    )
    stop = stop if stop is not None else threading.Event()
    active = {}
    admitted = 0
    fatal_error = None

    def renew_active():
        now = time.time()
        for _, task in active.values():
            if task["lease_until"] - now <= CLAIM_RENEWAL_MARGIN_SECONDS:
                store.renew(task, seconds=CLAIM_SECONDS, now=now)

    def checkpoint_result(result):
        renew_active()
        if checkpoint:
            checkpoint(watch.state, result)
        renew_active()

    try:
        # One database summary at start and at the end; counts_sampled_at dates it.
        telemetry.stage("весь Upwork: проверка сохранённого состояния", **watch.result(force=True))
        checkpoint_result(watch.result())
        with FetchPool(
            workers, transport_factory, 0, None, stop, halt_on_error=False, recycle_on_error=True
        ) as pool:
            while True:
                renew_active()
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
                        active[index] = role, task
                        admitted += 1
                        checkpoint_result(watch.result())
                        pool.inputs[index].put((parser, task))
                if not active and (
                    stop.is_set() or max_requests is not None and admitted >= max_requests
                ):
                    break
                try:
                    index, task, acquired, observation = pool.results.get(timeout=0.2)
                except queue.Empty:
                    continue
                renew_active()
                role, _ = active.pop(index)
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
                    "ожидание VPN Hub: задание отложено"
                    if isinstance(acquired.error, HubMaintenance)
                    else "весь Upwork: результат сохранён"
                )
                telemetry.stage(stage, **result)
                checkpoint_result(result)
        if fatal_error is not None:
            raise fatal_error
        if pool.close_errors:
            raise pool.close_errors[0]
        result = watch.result(force=True)
        checkpoint_result(result)
        return result
    finally:
        stop.set()
        for index in range(workers):
            store.release(watch.owner_prefix + ":" + str(index))


def arguments(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db", type=Path, default=DEFAULT_DB)
    cli.add_argument("--results", type=Path, default=UPWORK_V2_DB, help="v2 result database")
    cli.add_argument(
        "--refresh-days", type=float, default=7, help="re-read job pages this long; 0: never"
    )
    cli.add_argument("--state", type=Path, default=DEFAULT_STATE)
    cli.add_argument("--provider", default="auto")
    cli.add_argument("--workers", type=int, default=8)
    cli.add_argument("--poll", type=float, default=15)
    cli.add_argument("--max-poll", type=float, default=60)
    cli.add_argument("--per-ip", type=float, default=15)
    cli.add_argument("--max-requests", type=int)
    cli.add_argument("--solve-challenges", action="store_true")
    args = cli.parse_args(argv)
    if (
        not 2 <= args.workers <= 64
        or not all(math.isfinite(v) for v in (args.poll, args.max_poll, args.per_ip))
        or args.poll < 15
        or args.max_poll < args.poll
        or args.per_ip < 15
        or args.max_requests is not None
        and args.max_requests < 1
    ):
        cli.error("invalid watch limits; polling and per-IP pause must be at least 15 seconds")
    return args


def main(argv=None):
    args = arguments(argv)
    args.state.mkdir(parents=True, exist_ok=True)
    stop = threading.Event()
    code = 1
    outcome = "crashed"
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
        # Job pages are not archived: their data is taken now. Search pages stay (compressed)
        # because restarts resume pagination from the last one.
        store = Store(args.db, keep_bodies=LISTING_BODIES)
        gate = RateGate(stop, path=args.state / "rates.json", per_ip=args.per_ip)

        def factory():
            return PoliteTransport(
                parser.DOMAINS,
                provider=args.provider,
                gate=gate,
                solve_challenges=args.solve_challenges,
            )

        def checkpoint(state, result):
            write_json(args.state / "schedule.json", state)
            try:
                write_json(args.state / "result.json", result)
            except OSError as error:
                # result.json is for monitors and people; one of them holding it open on
                # Windows skips this copy, and the next result replaces it.
                if getattr(error, "winerror", None) not in SHARING_ERRORS:
                    raise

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
                results=args.results,
                incidents=args.state / "incidents",
                refresh_days=args.refresh_days,
            )
            print(json.dumps(result, ensure_ascii=False), flush=True)
            code = 2 if result["fatal"] else 0
            outcome = (
                "blocked"
                if result["fatal"]
                else "stopped" if (args.state / "STOP").exists() else "complete"
            )
            return code
        finally:
            stop.set()
            sentinel.join()
            try:
                store.close()
            finally:
                write_json(
                    args.state / "worker.json",
                    dict(receipt, ended_at=time.time(), exit_code=code, outcome=outcome),
                )


if __name__ == "__main__":
    raise SystemExit(main())
