"""Fiverr collector: one database holds the results and the queue of pages to fetch.

Ars, 2026-12-06: Fiverr keeps one database, in the shared layout of results.py. Its table
``queue`` lists every page URL once;
each worker thread takes the next ready page, gets it from the site adapter (fetch.py),
parses it with its entity in kinds/ and saves the entity and the pages it leads to in one
transaction. Nothing else is written there, and no raw page is kept: a page that fails is
kept as a debug file in incidents/ (Ars, 2026-12-05) and tried again later.

Order and refresh:
- the queue starts from the category directory; the directory leads to every category with
  the seller filters and sorts (kinds/directory.py), listings to their next pages and gigs,
  a gig to its seller and portfolio, a seller to its gigs and reviews;
- detail pages go before listings, so what a listing found is saved before the next listing;
- a done page is fetched again once its refresh time (REFRESH) has passed; a URL that is
  already queued is not reset by being found again, so a known gig waits for its refresh;
- media files: the best variant of every gallery and portfolio item goes to the queue as
  kind "media"; media workers download it from the CDN into fiverr-files/<sha256>.<ext>
  beside the database and note it in files; a file is fetched once;
- a failed page waits results.RETRY_PAUSES (1 min ... 1 day) and is tried again; 404/410
  end it at once and the last pause gives it up as 'failed', its incident kept (ADR-0008);
- a worker that takes a page moves its ready_at on by results.IN_WORK; nothing else keeps
  two workers apart, and a page fetched twice makes no new version (Ars, 2026-12-07).

    python -X utf8 -B run.py --module fl_curiosity.fiverr.collect --workers 4
"""

import argparse
import gzip
import hashlib
import json
import os
import re
from pathlib import Path
import sqlite3
import threading
import time
import traceback
from urllib.parse import urlsplit

from .. import telemetry
from ..artifacts import write_json
from ..model import ParseError
from ..paths import FIVERR_DATA, FIVERR_DB, FIVERR_FILES
from ..gateway import GatewayBusy, HTTPFailure, is_binary, pause_left
from ..results import (
    GONE_STATUSES,
    given_up,
    queue_add,
    queue_counts,
    queue_done,
    queue_fail,
    queue_later,
    queue_next_ready,
    queue_take,
    save_file,
    transaction,
    utc,
)
from .db.core import prepare
from .kinds import BY_KIND, kind_of
from . import fetch
from .fetch import MEDIA_HOSTS
from .urls import gig_url

DIRECTORY = "https://www.fiverr.com/categories"
DAY = 86400
# How long a done page stays done before it is fetched again.
REFRESH = {
    "directory": 7 * DAY,
    "listing": 1 * DAY,
    "gig": 7 * DAY,
    "seller": 7 * DAY,
    "reviews": 7 * DAY,
    "portfolio": 30 * DAY,
    "sitemap": 30 * DAY,
    "media": 100 * 365 * DAY,  # a downloaded file is kept, not fetched again
}
# The order in which ready pages are taken: what a listing found before the next listing.
ORDER = ("reviews", "portfolio", "seller", "gig", "listing", "directory", "sitemap")
MEDIA = ("media",)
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
# One media item (a gallery slide, a portfolio attachment) lists several variants of the
# same file; the first field here that the item has is downloaded.
VARIANTS = ("videoSrc", "stream_url", "mediaUrl", "media.original", "src", "media.medium")
ITEM = re.compile(r"^(.*?\.(?:slide|attachment))\.(.+)$")
# Which media of a page are downloaded: the gig's own gallery and work samples, the
# seller's intro video, and portfolio projects from the portfolio API (a gig page shows
# portfolio previews and the seller avatar; those are not taken).
MEDIA_SCOPES = {
    "gig": ("gig_gallery", "delivered_work", "seller_intro_video"),
    "portfolio": ("seller_portfolio",),
}
IDLE_SLEEP_MAX = 60
INCIDENTS = "incidents"
STATUS = "status.json"
HEARTBEAT_SECONDS = 30


def queue_url(url):
    """The queue key of a page: gig pages without their tracking query."""
    kind = kind_of(url)
    if kind is None:
        return None, None
    if kind.kind == "gig":
        url = gig_url(url)
    return url, kind.kind


def add(db, urls, now, kind=None):
    """Queue pages (or, with kind="media", files) not queued yet; returns how many were new."""
    added = 0
    for url in urls:
        if kind is None:
            url, kind_name = queue_url(url)
        else:
            kind_name = kind
        if kind_name is not None:
            added += queue_add(db, url, kind_name, now)
    return added


def media_wanted(kind, data):
    """The one variant to download of every media item a parsed page of kind references."""
    scopes = MEDIA_SCOPES.get(kind, ())
    references = list(data.get("media_references") or [])
    for project in data.get("projects") or []:
        references.extend(project["data"].get("media_references") or [])
    items = {}
    for reference in references:
        url = reference.get("url")
        if (
            not isinstance(url, str)
            or reference.get("requires_resolution")
            or reference.get("scope") not in scopes
            or urlsplit(url).scheme != "https"
            or urlsplit(url).hostname not in MEDIA_HOSTS
        ):
            continue
        path = reference.get("source_path") or ""
        match = ITEM.match(path)
        item, field = (match.group(1), match.group(2)) if match else (path, path)
        rank = VARIANTS.index(field) if field in VARIANTS else len(VARIANTS)
        key = (reference.get("scope"), reference.get("project_id"), item)
        if key not in items or rank < items[key][0]:
            items[key] = (rank, url)
    return sorted({url for _, url in items.values()})


def start(database):
    """Prepare the database and seed the directory."""
    prepare(database)
    with transaction(database) as db:
        add(db, [DIRECTORY], time.time())


def claim(database, now, kinds=ORDER):
    """The next ready page of these kinds; None when none is ready."""
    return queue_take(database, now, kinds)


def next_ready(database, kinds=ORDER):
    return queue_next_ready(database, kinds)


def counts(database):
    return queue_counts(database)


def save(database, task, body, now):
    """Parse a fetched page and save it with the pages it leads to; returns save counts."""
    kind = BY_KIND[task["kind"]]
    data = kind.parse(body, task["url"])
    observed_at = utc(now).isoformat()
    with transaction(database) as db:
        saved = dict(kind.save(db, data, observed_at))
        saved["queued"] = add(db, kind.leads_to(data), now)
        saved["media_queued"] = add(db, media_wanted(kind.kind, data), now, "media")
        saved["complete"] = bool(kind.complete(data))
        queue_done(db, task["url"], now + REFRESH[kind.kind], observed_at)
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
        queue_done(db, task["url"], now + REFRESH["media"], observed_at)
    return {"bytes": len(data)}


def fail(database, task, error, status, now):
    """A page that did not work: pending after a pause, or given up (404/410, last attempt)."""
    return queue_fail(database, task, error, status, now)


def incident(directory, task, error, status, body, headers, attempts, effective_url=None):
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
        "given_up": status not in GONE_STATUSES and given_up(attempts),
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


class Collector:
    """Page and media workers on one database; the site adapter gets every page and file."""

    def __init__(
        self,
        database,
        directory,
        *,
        files=None,
        workers=4,
        media_workers=0,
        page=fetch.get,
        media=fetch.media,
    ):
        self.database = Path(database)
        self.directory = Path(directory)
        self.files = Path(files) if files is not None else self.directory / "files"
        self.page = page
        self.media = media
        self.workers = workers
        self.media_workers = media_workers
        self.stopping = threading.Event()
        self.lock = threading.Lock()
        self.totals = {"fetched": 0, "saved": 0, "failed": 0, "media": 0}
        self.busy = 0  # pages being worked on now; idle (for tests) only when none is

    def count(self, name):
        with self.lock:
            self.totals[name] += 1

    def run(self, *, max_requests=None, until_idle=False):
        """Work until stopped (or, for tests and probes, until idle or max_requests)."""
        start(self.database)
        self.budget = max_requests
        self.until_idle = until_idle
        threads = [
            threading.Thread(target=self.work, args=(ORDER,), name=f"page-{n}")
            for n in range(self.workers)
        ] + [
            threading.Thread(target=self.work, args=(MEDIA,), name=f"media-{n}")
            for n in range(self.media_workers)
        ]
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
        summary = self.summary()
        telemetry.progress(summary)
        try:
            write_json(
                self.directory / STATUS,
                {"pid": os.getpid(), "updated_at": utc().isoformat(), **summary},
            )
        except (OSError, TypeError, ValueError):
            pass

    def summary(self):
        with self.lock:
            totals = dict(self.totals)
        return {**totals, "tasks": counts(self.database)}

    def work(self, kinds):
        while not self.stopping.is_set():
            with self.lock:
                if self.budget is not None and self.budget <= 0:
                    return
            left = pause_left()
            if left > 0:
                # The gateway said unavailable: every worker waits, none retries meanwhile.
                self.stopping.wait(left)
                continue
            with self.lock:
                self.busy += 1
            task = claim(self.database, time.time(), kinds)
            if task is None:
                with self.lock:
                    self.busy -= 1
                    busy = self.busy
                if self.until_idle:
                    # Idle only when no other worker may still queue more work.
                    if not busy:
                        return
                    self.stopping.wait(0.05)
                    continue
                self.idle(kinds)
                continue
            with self.lock:
                if self.budget is not None:
                    self.budget -= 1
            try:
                self.one(task)
            finally:
                with self.lock:
                    self.busy -= 1

    def idle(self, kinds):
        ready = next_ready(self.database, kinds)
        wait = IDLE_SLEEP_MAX if ready is None else ready - time.time()
        self.stopping.wait(min(IDLE_SLEEP_MAX, max(1.0, wait)))

    def one(self, task):
        """Fetch and save one page or file; True when it was saved."""
        body, status, headers, effective = None, 0, None, None
        try:
            if task["kind"] == "media":
                body, content_type = self.media(task["url"])
                self.count("fetched")
                save_media(self.database, self.files, task, body, content_type, time.time())
                self.count("media")
                return True
            response = self.page(task["url"])
            body, status, headers = response.body, response.status, response.headers
            effective = response.url
            self.count("fetched")
            save(self.database, task, body, time.time())
        except GatewayBusy as error:
            # Nothing reached Fiverr: the page waits the gateway's retry_after, no attempt spent;
            # work() holds every worker until the gateway's pause is over.
            queue_later(self.database, task["url"], time.time() + error.retry_after_seconds)
            return False
        except HTTPFailure as error:
            body = error.body if error.body is not None else body
            effective = error.url or effective
            self.failed(task, str(error), error.status_code, body, error.headers, url=effective)
            return False
        except (ParseError, ValueError) as error:
            message = f"{type(error).__name__}: {error}"
            self.failed(task, message, status, body, headers, url=effective)
            return False
        except Exception as error:
            message = type(error).__name__ + ": " + str(error)
            self.failed(task, message, status, body, headers, error, url=effective)
            return False
        self.count("saved")
        return True

    def failed(self, task, message, status, body, headers, error=None, *, url=None):
        self.count("failed")
        attempts = fail(self.database, task, message or "error", status, time.time())
        if error is not None:
            message += "\n" + "".join(traceback.format_exception(error)[-12:])
        if task["kind"] == "media" and body and is_binary(headers):
            body = None  # a media file is not a debug page
        incident(self.directory, task, message, status, body, headers, attempts, url)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db", type=Path, default=FIVERR_DB)
    cli.add_argument("--directory", type=Path, default=FIVERR_DATA / "collect")
    cli.add_argument("--files", type=Path, default=FIVERR_FILES, help="downloaded media")
    cli.add_argument("--workers", type=int, default=4)
    cli.add_argument("--media-workers", type=int, default=2)
    cli.add_argument("--max-requests", type=int)
    args = cli.parse_args(argv)
    if not 1 <= args.workers <= 64 or not 0 <= args.media_workers <= 64:
        cli.error("invalid collection limits")
    if args.max_requests is not None and args.max_requests < 1:
        cli.error("invalid --max-requests")
    args.directory.mkdir(parents=True, exist_ok=True)
    collector = Collector(
        args.db,
        args.directory,
        files=args.files,
        workers=args.workers,
        media_workers=args.media_workers,
    )
    with telemetry.observe("fiverr", "fl_curiosity.fiverr.collect"):
        result = collector.run(
            max_requests=args.max_requests, until_idle=args.max_requests is not None
        )
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
