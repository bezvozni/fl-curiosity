"""Fiverr collector: one database (v7) holds the results and the queue of pages to fetch.

Ars, 2026-12-06: Fiverr keeps one database. Its table ``queue`` lists every page URL once;
each worker thread takes the next ready page, fetches it through its own Hub transport,
parses it with its entity in kinds/ and saves the entity and the pages it leads to in one
transaction. Nothing else is written there, and no raw page is kept: a page that fails is
kept as a debug file in incidents/ (Ars, 2026-12-05) and tried again later.

Order and refresh:
- the queue starts from the category directory; the directory leads to every category with
  the seller filters and sorts (kinds/directory.py), listings to their next pages and gigs,
  a gig to its seller and portfolio, a seller to its gigs and reviews;
- detail pages go before listings, so what a listing found is saved before the next listing;
- a done page is fetched again once its refresh time (REFRESH) has passed; a URL that is
  already queued is not reset by being found again, so a gig in v7 waits for its refresh;
- a failed page waits store.RETRY_PAUSES (1 min ... 1 day) and is tried again; only
  404/410 end it (ADR-0008). One collector per database: a start resets 'running' pages.

    python -X utf8 -B run.py --module fl_curiosity.fiverr.collect --workers 4 --solve-challenges
"""

import argparse
from datetime import datetime, timezone
import gzip
import hashlib
import json
from pathlib import Path
import sqlite3
import threading
import time
import traceback

from .. import telemetry
from ..artifacts import write_json
from ..model import BlockedError, ParseError
from ..paths import FIVERR_DATA, FIVERR_V7_DB
from ..store import GONE_STATUSES, retry_pause
from ..transport import HTTPFailure, HubMaintenance
from .db.core import prepare, transaction
from .kinds import BY_KIND, kind_of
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
}
# The order in which ready pages are taken: what a listing found before the next listing.
ORDER = ("reviews", "portfolio", "seller", "gig", "listing", "directory", "sitemap")
MAINTENANCE_PAUSE = 30
IDLE_SLEEP_MAX = 60
INCIDENTS = "incidents"

ADD = """
INSERT INTO queue(url,kind,status,attempts,ready_at,added_at) VALUES(?,?,'pending',0,?,?)
ON CONFLICT(url) DO NOTHING
"""
NEXT = """
SELECT url,kind,attempts FROM queue
WHERE kind=? AND status IN ('pending','done') AND ready_at<=?
ORDER BY ready_at LIMIT 1
"""
DONE = """
UPDATE queue SET status='done',attempts=0,error=NULL,ready_at=?,done_at=? WHERE url=?
"""
FAILED = "UPDATE queue SET status=?,attempts=?,error=?,ready_at=? WHERE url=?"
LATER = "UPDATE queue SET status='pending',ready_at=? WHERE url=?"


def utc(moment=None):
    return datetime.fromtimestamp(time.time() if moment is None else moment, timezone.utc)


def queue_url(url):
    """The queue key of a page: gig pages without their tracking query."""
    kind = kind_of(url)
    if kind is None:
        return None, None
    if kind.kind == "gig":
        url = gig_url(url)
    return url, kind.kind


def add(db, urls, now):
    """Queue pages not queued yet; returns how many were new."""
    added = 0
    for url in urls:
        url, kind = queue_url(url)
        if kind is not None:
            added += db.execute(ADD, (url, kind, now, utc(now).isoformat())).rowcount
    return added


def start(database):
    """Prepare v7, reset pages left running by a stopped collector and seed the directory."""
    prepare(database)
    now = time.time()
    with transaction(database) as db:
        db.execute("UPDATE queue SET status='pending' WHERE status='running'")
        add(db, [DIRECTORY], now)


def claim(database, now):
    """The next ready page, marked running; None when no page is ready."""
    with transaction(database) as db:
        for kind in ORDER:
            row = db.execute(NEXT, (kind, now)).fetchone()
            if row is not None:
                db.execute("UPDATE queue SET status='running' WHERE url=?", (row[0],))
                return {"url": row[0], "kind": row[1], "attempts": row[2]}
    return None


def next_ready(database):
    with transaction(database) as db:
        value = db.execute(
            "SELECT min(ready_at) FROM queue WHERE status IN ('pending','done')"
        ).fetchone()[0]
    return value


def counts(database):
    with transaction(database) as db:
        rows = db.execute("SELECT status,count(*) FROM queue GROUP BY status").fetchall()
    return dict(rows)


def save(database, task, body, now):
    """Parse a fetched page and save it with the pages it leads to; returns save counts."""
    kind = BY_KIND[task["kind"]]
    data = kind.parse(body, task["url"])
    observed_at = utc(now).isoformat()
    with transaction(database) as db:
        saved = dict(kind.save(db, data, observed_at))
        saved["queued"] = add(db, kind.leads_to(data), now)
        saved["complete"] = bool(kind.complete(data))
        db.execute(DONE, (now + REFRESH[kind.kind], observed_at, task["url"]))
    return saved


def fail(database, task, error, status, now):
    """A page that did not work: pending after a pause, or failed for good on 404/410."""
    attempts = task["attempts"] + 1
    status_name = "failed" if status in GONE_STATUSES else "pending"
    with transaction(database) as db:
        db.execute(
            FAILED,
            (status_name, attempts, error[:500], now + retry_pause(attempts), task["url"]),
        )
    return attempts


def incident(directory, task, error, status, body, headers, attempts):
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
        "kind": task["kind"],
        "attempt": attempts,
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
    """N workers on one v7 database; each worker owns its transport (one session, one lease)."""

    def __init__(self, database, directory, transport_factory, *, workers=4, pause=0.5):
        self.database = Path(database)
        self.directory = Path(directory)
        self.transport_factory = transport_factory
        self.workers = workers
        self.pause = pause
        self.stopping = threading.Event()
        self.lock = threading.Lock()
        self.totals = {"fetched": 0, "saved": 0, "failed": 0}

    def count(self, name):
        with self.lock:
            self.totals[name] += 1

    def run(self, *, max_requests=None, until_idle=False):
        """Work until stopped (or, for tests and probes, until idle or max_requests)."""
        start(self.database)
        self.budget = max_requests
        self.until_idle = until_idle
        threads = [
            threading.Thread(target=self.work, name=f"fiverr-{n}", daemon=True)
            for n in range(self.workers)
        ]
        for thread in threads:
            thread.start()
        try:
            while any(thread.is_alive() for thread in threads):
                for thread in threads:
                    thread.join(1)
                telemetry.progress(self.summary())
        except KeyboardInterrupt:
            self.stopping.set()
            for thread in threads:
                thread.join()
        return self.summary()

    def summary(self):
        with self.lock:
            totals = dict(self.totals)
        return {**totals, "tasks": counts(self.database)}

    def work(self):
        transport = None
        try:
            while not self.stopping.is_set():
                with self.lock:
                    if self.budget is not None and self.budget <= 0:
                        return
                task = claim(self.database, time.time())
                if task is None:
                    if self.until_idle:
                        # Idle only when no other worker may still queue more pages.
                        if not counts(self.database).get("running"):
                            return
                        self.stopping.wait(0.05)
                        continue
                    self.idle()
                    continue
                with self.lock:
                    if self.budget is not None:
                        self.budget -= 1
                if transport is None:
                    transport = self.transport_factory()
                if not self.one(transport, task):
                    # Any failure starts the next page on a new session and route.
                    transport.close()
                    transport = None
                if self.pause:
                    self.stopping.wait(self.pause)
        finally:
            if transport is not None:
                transport.close()

    def idle(self):
        ready = next_ready(self.database)
        wait = IDLE_SLEEP_MAX if ready is None else ready - time.time()
        self.stopping.wait(min(IDLE_SLEEP_MAX, max(1.0, wait)))

    def one(self, transport, task):
        """Fetch, parse and save one page; True when it was saved."""
        body, status, headers = None, 0, None
        try:
            body, status, _ = transport.get(task["url"])
            headers = dict(getattr(transport, "last_headers", None) or {})
            self.count("fetched")
            save(self.database, task, body, time.time())
        except HubMaintenance:
            # The Hub had no route before any request: the page waits, no attempt is spent.
            with transaction(self.database) as db:
                db.execute(LATER, (time.time() + MAINTENANCE_PAUSE, task["url"]))
            self.stopping.wait(MAINTENANCE_PAUSE)
            return False
        except HTTPFailure as error:
            body = error.body if error.body is not None else body
            self.failed(task, str(error), error.status_code, body, transport)
            return False
        except (ParseError, BlockedError, ValueError) as error:
            self.failed(task, f"{type(error).__name__}: {error}", status, body, transport)
            return False
        except Exception as error:
            message = type(error).__name__ + ": " + str(error)
            self.failed(task, message, status, body, transport, error)
            return False
        self.count("saved")
        return True

    def failed(self, task, message, status, body, transport, error=None):
        self.count("failed")
        attempts = fail(self.database, task, message or "error", status, time.time())
        headers = getattr(transport, "last_headers", None)
        if error is not None:
            message += "\n" + "".join(traceback.format_exception(error)[-12:])
        incident(self.directory, task, message, status, body, headers, attempts)


def main(argv=None):
    from ..fiverr.internals.catalogue_transport import catalogue_transport

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db", type=Path, default=FIVERR_V7_DB)
    cli.add_argument("--directory", type=Path, default=FIVERR_DATA / "collect")
    cli.add_argument("--workers", type=int, default=4)
    cli.add_argument("--pause", type=float, default=0.5)
    cli.add_argument("--max-requests", type=int)
    cli.add_argument("--solve-challenges", action="store_true")
    args = cli.parse_args(argv)
    if not 1 <= args.workers <= 64 or args.pause < 0:
        cli.error("invalid collection limits")
    if args.max_requests is not None and args.max_requests < 1:
        cli.error("invalid --max-requests")
    args.directory.mkdir(parents=True, exist_ok=True)

    def transport():
        return catalogue_transport(solve_challenges=args.solve_challenges, ledger=args.directory)

    collector = Collector(
        args.db, args.directory, transport, workers=args.workers, pause=args.pause
    )
    with telemetry.observe("fiverr", "fl_curiosity.fiverr.collect"):
        result = collector.run(
            max_requests=args.max_requests, until_idle=args.max_requests is not None
        )
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
