"""The collector every platform runs: queue, page and media workers, incidents, heartbeat.

One database per platform (storage) holds the results and the queue. Each worker thread
takes the next ready page in the platform's order, gets it from the site adapter, parses it
with its kind (kinds/), writes what the page saw and queues the pages it leads to, all in one
transaction, and marks the page done until its refresh time. Nothing else is written there,
and no raw page is kept: a page that fails is kept as a debug file in incidents/ and tried
again later (storage.RETRY_PAUSES, ADR-0008).

What differs between platforms is a ``Site``: the seeds, the order of page kinds, refresh
times, which pages a saved page leads to, and media. Workers are kept apart by nothing but
the queue's ready_at (storage.IN_WORK): a page fetched twice makes no new version.

Data checks (storage/integrity.py): the rules of a platform's database reject a row that cannot be
right, so its page is an incident like any other; every INTEGRITY_SECONDS a read-only report
of the whole database goes to integrity.json beside status.json (the morning report reads it).

The collector recovers by itself: an error in a page is an incident and the
next page; an error around the queue is an incident and a pause; a crash of the whole run is
an incident and a restart. Stopping is killing the process (collector.stop).
"""

import logging
import os
from pathlib import Path
import threading
import time
import traceback

from . import offload, telemetry
from .artifacts import write_json
from .gateway import GatewayBusy, HTTPFailure, is_binary, pause_left
from .storage import GONE_STATUSES, connect, given_up, integrity
from .storage.clock import utc
from .storage.queue import (
    BUSY_PAGE,
    queue_counts,
    queue_fail,
    queue_later,
    queue_next_ready,
    queue_take,
)
from .incidents import incident, trouble
from .pages import add, save, save_media, start
from .site import MEDIA

IDLE_SLEEP_MAX = 60

STATUS = "status.json"

INTEGRITY = "integrity.json"

INTEGRITY_SECONDS = 6 * 3600

HEARTBEAT_SECONDS = 30

TROUBLE_PAUSE = 5  # after an error around the queue (a locked database ...)

RESTART_PAUSE = 30  # after a crash of the whole run

log = logging.getLogger("fl_curiosity.collector")


class Collector:
    """Page and media workers on one database; the site adapter gets every page and file."""

    def __init__(self, site, database, directory, *, files=None, workers=4, media_workers=0):
        self.site = site
        self.database = Path(database)
        self.directory = Path(directory)
        self.files = Path(files) if files is not None else self.directory / "files"
        self.workers = workers
        # FL_CURIOSITY_MEDIA (collector.offload): off keeps media tasks waiting in the queue.
        self.media = offload.settings(site.name)
        downloads = site.media is not None and self.media.mode != "off"
        self.media_workers = media_workers if downloads else 0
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
            "%s collector started: %d page workers, %d media workers, media %s, database %s",
            self.site.name,
            self.workers,
            self.media_workers,
            self.media.mode,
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
        if self.media.mode == "cloud" and self.site.media is not None and not until_idle:
            threads.append(threading.Thread(target=self.move_files, name="offload"))
        for thread in threads:
            thread.daemon = True
            thread.start()
        try:
            beat = 0.0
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

    def move_files(self):
        """Cloud mode: place old downloaded files by the site's layout and move them to the
        remote, batch after batch while old files are left (the first run moves the backlog),
        then every OFFLOAD_SECONDS. A failed batch is tried again after minutes
        (offload.retry_after), and a wait that spans a sleep of the machine ends when it wakes
        (offload.rest)."""
        failures = 0
        while not self.stopping.is_set():
            more = False
            delay = offload.OFFLOAD_SECONDS
            try:
                moved = offload.offload(
                    self.database,
                    self.files,
                    self.media.remote,
                    places=self.site.places,
                    rclone=self.media.rclone,
                    now=time.time(),
                    site=self.site.name,
                )
                more = moved["more"]
                failures = 0
                if moved["moved"]:
                    log.info(
                        "%s moved %d files (%d bytes) to %s",
                        self.site.name,
                        moved["moved"],
                        moved["bytes"],
                        self.media.remote,
                    )
            except Exception as error:  # a failed upload never stops collection
                self.count("troubles")
                log.warning("%s offload failed: %s", self.site.name, error)
                trouble(self.directory, "offload", error)
                failures += 1
                delay = offload.retry_after(failures)
            slept = offload.rest(self.stopping, 0 if more else delay)
            if slept:
                log.info(
                    "%s offload: the machine slept about %d s, starting a batch now",
                    self.site.name,
                    slept,
                )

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
            # The gateway said unavailable to this worker, or to all of them (gateway.pause).
            with telemetry.waiting(self.site.name, "gateway_unavailable", left):
                self.stopping.wait(left)
            return True
        with self.lock:
            self.busy += 1
        try:
            started = time.time_ns()
            task = queue_take(self.database, time.time(), kinds)
            taken = (started, time.time_ns())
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
            # Nothing reached the site: the page waits a minute at most, no attempt
            # spent; step() holds this worker, or all, until the pause is over.
            work.gateway_busy(error)
            queue_later(
                self.database, task["url"], time.time() + min(error.retry_after_seconds, BUSY_PAGE)
            )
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
