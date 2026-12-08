"""The collector every platform runs: queue, page and media workers, incidents, heartbeat.

One database per platform (storage) holds the results and the queue. Each worker thread
takes the next ready page in the platform's order, gets it from the site adapter, parses it
with its kind (kinds/), writes what the page saw and queues the pages it leads to, all in one
transaction, and marks the page done until its refresh time. Nothing else is written there,
and no raw page is kept: a page that fails is kept as a debug file in incidents/ (Ars,
2026-12-05) and tried again later (storage.RETRY_PAUSES, ADR-0008).

What differs between platforms is a ``Site``: the seeds, the order of page kinds, refresh
times, which pages a saved page leads to, and media. Workers are kept apart by nothing but
the queue's ready_at (storage.IN_WORK): a page fetched twice makes no new version.

Data checks (storage/integrity.py): the rules of a platform's database reject a row that cannot be
right, so its page is an incident like any other; every INTEGRITY_SECONDS a read-only report
of the whole database goes to integrity.json beside status.json (the morning report reads it).

The collector recovers by itself (Ars, 2026-12-06): an error in a page is an incident and the
next page; an error around the queue is an incident and a pause; a crash of the whole run is
an incident and a restart. Stopping is killing the process (fl_curiosity.stop).
"""

import argparse
from dataclasses import dataclass, field
import gzip
import hashlib
import json
import logging
import os
from pathlib import Path
import threading
import time
import traceback
from typing import Callable

from . import telemetry
from .artifacts import write_json
from .gateway import GatewayBusy, HTTPFailure, is_binary, pause_left
from .storage import GONE_STATUSES, connect, given_up, integrity, save_file, transaction, utc
from .storage.queue import (
    queue_add,
    queue_counts,
    queue_done,
    queue_due,
    queue_fail,
    queue_later,
    queue_next_ready,
    queue_rest,
    queue_revive,
    queue_take,
    queue_wake,
)

IDLE_SLEEP_MAX = 60
INCIDENTS = "incidents"
STATUS = "status.json"
INTEGRITY = "integrity.json"
INTEGRITY_SECONDS = 6 * 3600
HEARTBEAT_SECONDS = 30
TROUBLE_PAUSE = 5  # after an error around the queue (a locked database ...)
RESTART_PAUSE = 30  # after a crash of the whole run
log = logging.getLogger("fl_curiosity.collector")
HOUR = 3600
DAY = 86400
NEVER = 100 * 365 * DAY  # a page read once is never fetched again
MEDIA = "media"
EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "audio/mpeg": ".mp3",
    "application/pdf": ".pdf",
}


def no_media(kind, data):
    return []


@dataclass(frozen=True)
class Follow:
    """Pages a saved page leads to: add queues new URLs only; wake also makes known ones ready;
    rest maps URL prefixes not wanted now to the seconds every queued URL that starts with one
    waits (nothing new is queued); due maps URL prefixes to the seconds by which every queued
    URL that starts with one is ready (a page wanted again after a rest)."""

    add: list = field(default_factory=list)
    wake: list = field(default_factory=list)
    rest: dict = field(default_factory=dict)
    due: dict = field(default_factory=dict)


def follow_leads(kind, data, created):
    """The default: every URL the kind leads to, queued once."""
    return Follow(add=list(kind.leads_to(data)))


@dataclass(frozen=True)
class Site:
    name: str  # parser.platform of the telemetry (service parser-<name>) and log name
    prepare: Callable  # prepare(database)
    kinds: object  # the platform's kinds module: BY_KIND, kind_of
    seeds: tuple  # URLs queued at every start (once)
    order: tuple  # page kinds in the order ready pages are taken
    refresh: Callable  # refresh(kind_name, data) -> seconds until the page is fetched again
    page: Callable  # the site adapter: page(url) -> gateway.Response
    queue_url: Callable = None  # queue_url(url) -> (url, kind name) or (None, None)
    follow: Callable = follow_leads  # follow(kind, data, created) -> Follow
    media_wanted: Callable = no_media  # media_wanted(kind_name, data) -> file URLs
    media: Callable = None  # media(url) -> (bytes, content type)
    # instead(kind_name, url) -> URLs queued, in the same transaction, when a page is given up
    # (not gone), so what the page would have led to is not lost with it.
    instead: Callable = None
    # The platform's data checks: a module with RULES and CHECKS (<platform>/db/rules.py).
    integrity: object = None

    def seed_urls(self):
        """The queue URLs of the seeds: the pages collection starts from, never given up."""
        return {url for url, _ in map(self.key, self.seeds) if url is not None}

    def key(self, url):
        if self.queue_url is not None:
            return self.queue_url(url)
        kind = self.kinds.kind_of(url)
        return (url, kind.kind) if kind is not None else (None, None)


def add(site, db, urls, now, *, wake=False, kind=None):
    """Queue pages (kind="media": files); wake makes queued ones ready now. Returns new ones."""
    added = 0
    for url in urls:
        if kind is None:
            url, name = site.key(url)
        else:
            name = kind
        if name is None:
            continue
        if wake:
            queue_wake(db, url, name, now)
        else:
            added += queue_add(db, url, name, now)
    return added


def start(site, database):
    """Prepare the database and seed it; a seed given up before is ready again (issue #148)."""
    site.prepare(database)
    now = time.time()
    with transaction(database) as db:
        add(site, db, site.seeds, now)
        for url in site.seed_urls():
            queue_revive(db, url, now)


def save(site, database, task, body, now):
    """Parse a fetched page and save it with the pages it leads to; returns save counts."""
    kind = site.kinds.BY_KIND[task["kind"]]
    with telemetry.step("parse page"):
        data = kind.parse(body, task["url"])
    observed_at = utc(now).isoformat()
    with telemetry.step("save records"), transaction(database) as db:
        saved = dict(kind.save(db, data, observed_at))
        following = site.follow(kind, data, saved.pop("created", []))
        saved["queued"] = add(site, db, following.add, now)
        add(site, db, following.wake, now, wake=True)
        for prefix, seconds in following.rest.items():
            queue_rest(db, prefix, now + seconds)
        for prefix, seconds in following.due.items():
            queue_due(db, prefix, now + seconds)
        saved["media_queued"] = add(site, db, site.media_wanted(kind.kind, data), now, kind=MEDIA)
        saved["complete"] = bool(kind.complete(data))
        queue_done(db, task["url"], now + site.refresh(kind.kind, data), observed_at)
    return saved


def save_media(database, files, task, data, content_type, now):
    """Write a downloaded file into files/<sha256>.<ext> (once) and note it by URL."""
    digest = hashlib.sha256(data).hexdigest()
    folder = Path(files)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (digest + EXTENSIONS.get(content_type, ".bin"))
    if not path.exists():
        temporary = path.with_name(path.name + ".part")
        temporary.write_bytes(data)
        temporary.replace(path)
    observed_at = utc(now).isoformat()
    with transaction(database) as db:
        save_file(db, task["url"], digest, path.name, len(data), content_type, observed_at)
        queue_done(db, task["url"], now + NEVER, observed_at)
    return len(data)


def incident(
    directory, task, error, status, body, headers, attempts, effective_url=None, final=None
):
    """incidents/<time>-<hash>.json (+ .body.gz): what an agent needs to debug the page.

    The same format samples.py --from-incident reads. A failed write never stops the work.
    """
    now = utc()
    name = (
        now.strftime("%Y%m%dT%H%M%S%fZ")
        + "-"
        + hashlib.sha256(task["url"].encode()).hexdigest()[:12]
    )
    folder = Path(directory) / INCIDENTS
    record = {
        "recorded_at": now.isoformat(),
        "url": task["url"],
        "effective_url": effective_url,
        "kind": task["kind"],
        "attempt": attempts,
        "given_up": (
            status not in GONE_STATUSES and given_up(attempts) if final is None else final
        ),
        "error": error,
        "http_status": status or None,
        "headers": {str(k): str(v) for k, v in (headers or {}).items()},
        "body_file": None,
        "body_bytes": len(body) if body else None,
    }
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if body:
            record["body_file"] = name + ".body.gz"
            (folder / record["body_file"]).write_bytes(gzip.compress(body))
        write_json(folder / (name + ".json"), record)
    except (OSError, TypeError, ValueError):
        pass


def trouble(directory, where, error):
    """incidents/<time>-<where>.json for an error outside one page (queue, crash)."""
    now = utc()
    record = {
        "recorded_at": now.isoformat(),
        "where": where,
        "error": type(error).__name__ + ": " + str(error),
        "traceback": "".join(traceback.format_exception(error)[-12:]),
    }
    try:
        folder = Path(directory) / INCIDENTS
        folder.mkdir(parents=True, exist_ok=True)
        write_json(folder / (now.strftime("%Y%m%dT%H%M%S%fZ") + "-" + where + ".json"), record)
    except (OSError, TypeError, ValueError):
        pass


class Collector:
    """Page and media workers on one database; the site adapter gets every page and file."""

    def __init__(self, site, database, directory, *, files=None, workers=4, media_workers=0):
        self.site = site
        self.database = Path(database)
        self.directory = Path(directory)
        self.files = Path(files) if files is not None else self.directory / "files"
        self.workers = workers
        self.media_workers = media_workers if site.media is not None else 0
        self.seed_urls = site.seed_urls()
        self.stopping = threading.Event()
        self.lock = threading.Lock()
        self.totals = {"fetched": 0, "saved": 0, "failed": 0, "media": 0, "troubles": 0}
        self.busy = 0  # pages being worked on now; idle (for tests) only when none is
        self.budget = None
        self.until_idle = False
        telemetry.watch_queue(self, site.name)

    def count(self, name):
        with self.lock:
            self.totals[name] += 1

    def run(self, *, max_requests=None, until_idle=False):
        """Work until stopped (or, for tests and probes, until idle or max_requests)."""
        start(self.site, self.database)
        log.info(
            "%s collector started: %d page workers, %d media workers, database %s",
            self.site.name,
            self.workers,
            self.media_workers,
            self.database,
        )
        self.budget = max_requests
        self.until_idle = until_idle
        threads = [
            threading.Thread(target=self.work, args=(self.site.order,), name=f"page-{n}")
            for n in range(self.workers)
        ] + [
            threading.Thread(target=self.work, args=((MEDIA,),), name=f"media-{n}")
            for n in range(self.media_workers)
        ]
        if self.site.integrity is not None and not until_idle:
            threads.append(threading.Thread(target=self.check_data, name="integrity"))
        for thread in threads:
            thread.daemon = True
            thread.start()
        try:
            beat = 0
            while any(thread.is_alive() for thread in threads):
                for thread in threads:
                    thread.join(1)
                if time.monotonic() - beat >= HEARTBEAT_SECONDS:
                    beat = time.monotonic()
                    self.heartbeat()
        except KeyboardInterrupt:
            self.stopping.set()
            for thread in threads:
                thread.join()
        return self.summary()

    def heartbeat(self):
        """status.json in the collector folder: the morning report reads its age as a pulse."""
        try:
            summary = self.summary()
            write_json(
                self.directory / STATUS,
                {"pid": os.getpid(), "updated_at": utc().isoformat(), **summary},
            )
        except Exception as error:  # a pulse never stops collection
            self.count("troubles")
            log.warning("%s heartbeat failed: %s", self.site.name, error)
            trouble(self.directory, "heartbeat", error)

    def check_data(self):
        """integrity.json every INTEGRITY_SECONDS: what is broken or missing in the database."""
        while not self.stopping.is_set():
            try:
                result = integrity.report(
                    self.database, self.site.integrity.RULES, self.site.integrity.CHECKS
                )
                write_json(self.directory / INTEGRITY, result)
                found = [
                    f"{item['name']} {item['count']}"
                    for item in result["findings"]
                    if item["kind"] == "broken" and item["count"] != 0
                ]
                if found:
                    log.warning("%s data broken: %s", self.site.name, ", ".join(found))
            except Exception as error:  # a check never stops collection
                self.count("troubles")
                log.warning("%s data check failed: %s", self.site.name, error)
                trouble(self.directory, "integrity", error)
            self.stopping.wait(INTEGRITY_SECONDS)

    def summary(self):
        with self.lock:
            totals = dict(self.totals)
        return {**totals, "tasks": queue_counts(self.database)}

    def queue_sizes(self):
        """{(kind, status): rows} of the queue, read-only (the telemetry gauge, every send)."""
        db = connect(self.database, "ro")
        try:
            rows = db.execute("SELECT kind,status,count(*) FROM queue GROUP BY kind,status")
            return {(kind, status): count for kind, status, count in rows}
        finally:
            db.close()

    def queue_ready(self):
        """{kind: rows} a worker may take now (as queue_take chooses), read-only."""
        db = connect(self.database, "ro")
        try:
            rows = db.execute(
                "SELECT kind,count(*) FROM queue WHERE status IN ('pending','done')"
                " AND ready_at<=? GROUP BY kind",
                (time.time(),),
            )
            return dict(rows)
        finally:
            db.close()

    def work(self, kinds):
        while not self.stopping.is_set():
            try:
                if not self.step(kinds):
                    return
            except Exception as error:
                self.count("troubles")
                log.error("%s queue error, the worker pauses: %s", self.site.name, error)
                trouble(self.directory, "queue", error)
                self.stopping.wait(TROUBLE_PAUSE)

    def step(self, kinds):
        """Take and work one page; False when this worker is done (bounded runs only)."""
        with self.lock:
            if self.budget is not None and self.budget <= 0:
                return False
        left = pause_left()
        if left > 0:
            # The gateway said unavailable: every worker waits, none retries meanwhile.
            with telemetry.waiting(self.site.name, "gateway_unavailable", left):
                self.stopping.wait(left)
            return True
        with self.lock:
            self.busy += 1
        try:
            taken = time.time_ns()
            task = queue_take(self.database, time.time(), kinds)
            taken = (taken, time.time_ns())
        except Exception:
            with self.lock:
                self.busy -= 1
            raise
        if task is None:
            with self.lock:
                self.busy -= 1
                busy = self.busy
            if self.until_idle:
                # Idle only when no other worker may still queue more work.
                if not busy:
                    return False
                self.stopping.wait(0.05)
                return True
            self.idle(kinds)
            return True
        with self.lock:
            if self.budget is not None:
                self.budget -= 1
        try:
            self.one(task, taken)
        finally:
            with self.lock:
                self.busy -= 1
        return True

    def idle(self, kinds):
        ready = queue_next_ready(self.database, kinds)
        wait = IDLE_SLEEP_MAX if ready is None else ready - time.time()
        wait = min(IDLE_SLEEP_MAX, max(1.0, wait))
        with telemetry.waiting(self.site.name, "queue_empty", wait):
            self.stopping.wait(wait)

    def one(self, task, taken=None):
        """Fetch and save one page or file; True when it was saved."""
        taken = taken or (time.time_ns(), time.time_ns())
        with telemetry.work(self.site.name, task, task["attempts"] + 1, taken) as work:
            return self.attempt(task, work)

    def attempt(self, task, work):
        body, status, headers, effective = None, 0, None, None
        try:
            if task["kind"] == MEDIA:
                with telemetry.step("fetch file"):
                    body, content_type = self.site.media(task["url"])
                self.count("fetched")
                with telemetry.step("save file"):
                    size = save_media(
                        self.database, self.files, task, body, content_type, time.time()
                    )
                work.file_saved(size)
                self.count("media")
                return True
            with telemetry.step("fetch page") as fetching:
                response = self.site.page(task["url"])
                fetching.set_attribute("http.response.status_code", response.status)
            body, status, headers = response.body, response.status, response.headers
            effective = response.url
            self.count("fetched")
            work.saved(save(self.site, self.database, task, body, time.time()))
        except GatewayBusy as error:
            # Nothing reached the site: the page waits the gateway's retry_after, no attempt
            # spent; step() holds every worker until the gateway's pause is over.
            work.gateway_busy(error)
            queue_later(self.database, task["url"], time.time() + error.retry_after_seconds)
            return False
        except HTTPFailure as error:
            body = error.body if error.body is not None else body
            effective = error.url or effective
            reason = telemetry.error_type(error)
            self.failed(
                work,
                reason,
                task,
                str(error),
                error.status_code,
                body,
                error.headers,
                url=effective,
            )
            return False
        except Exception as error:
            reason = type(error).__name__
            message = f"{reason}: {error}"
            # A parse error (ParseError is a ValueError) is explained by its page; anything
            # else also keeps its traceback in the incident.
            trace = None if isinstance(error, ValueError) else error
            self.failed(work, reason, task, message, status, body, headers, trace, url=effective)
            return False
        self.count("saved")
        return True

    def failed(self, work, reason, task, message, status, body, headers, error=None, *, url=None):
        """A page that did not work: queue it again (or give it up) and write the incident."""
        self.count("failed")
        now = time.time()
        keep = task["url"] in self.seed_urls

        def instead(db):
            # The failure is recorded even if this goes wrong.
            try:
                add(self.site, db, self.site.instead(task["kind"], task["url"]), now)
            except Exception:
                log.exception("%s instead of %s failed", self.site.name, task["url"])

        replace = self.site.instead is not None and not keep and given_up(task["attempts"] + 1)
        attempts = queue_fail(
            self.database,
            task,
            message or "error",
            status,
            now,
            instead if replace else None,
            keep=keep,
        )
        gone = status in GONE_STATUSES and not keep
        final = not keep and (gone or given_up(attempts))
        work.failed(reason, message, status, gone=gone, final=final)
        if final and not gone:
            log.warning(
                "%s page given up after %d attempts: %s %s: %s",
                self.site.name,
                attempts,
                task["kind"],
                task["url"],
                (message or "error")[:300],
            )
        if error is not None:
            message += "\n" + "".join(traceback.format_exception(error)[-12:])
        if task["kind"] == MEDIA and body and is_binary(headers):
            body = None  # a media file is not a debug page
        given = final and not gone
        incident(self.directory, task, message, status, body, headers, attempts, url, given)


def run_forever(collector, *, max_requests=None):
    """Run; a crash is an incident and a restart after a pause. A bounded run ends."""
    bounded = max_requests is not None
    telemetry.show_logs()
    while True:
        try:
            result = collector.run(max_requests=max_requests, until_idle=bounded)
        except KeyboardInterrupt:
            raise
        except Exception as error:
            trouble(collector.directory, "crash", error)
            if bounded:
                raise
            log.exception(
                "%s collector crashed, restart in %d s", collector.site.name, RESTART_PAUSE
            )
            time.sleep(RESTART_PAUSE)
            continue
        if bounded or collector.stopping.is_set():
            return result
        # Every worker returned without a stop: start them again.
        log.warning("%s: every worker stopped, restart in %d s", collector.site.name, RESTART_PAUSE)
        time.sleep(RESTART_PAUSE)


def main(site, argv, *, description, database, directory, workers, files=None, media_workers=None):
    """A platform's command line: run its collector until killed (or for --max-requests).

    files and media_workers are given for a platform that downloads files (site.media).
    """
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument("--db", type=Path, default=database)
    cli.add_argument("--directory", type=Path, default=directory)
    if files is not None:
        cli.add_argument("--files", type=Path, default=files, help="downloaded files")
        cli.add_argument("--media-workers", type=int, default=media_workers)
    cli.add_argument("--workers", type=int, default=workers)
    cli.add_argument("--max-requests", type=int)
    args = cli.parse_args(argv)
    media = getattr(args, "media_workers", 0)
    if not 1 <= args.workers <= 64 or not 0 <= media <= 64:
        cli.error("invalid collection limits")
    if args.max_requests is not None and args.max_requests < 1:
        cli.error("invalid --max-requests")
    args.directory.mkdir(parents=True, exist_ok=True)
    collector = Collector(
        site,
        args.db,
        args.directory,
        files=getattr(args, "files", None),
        workers=args.workers,
        media_workers=media,
    )
    result = run_forever(collector, max_requests=args.max_requests)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0
