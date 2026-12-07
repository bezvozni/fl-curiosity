"""One result database per platform, the same layout for every platform (issue #123).

Ars, 2026-12-07: the databases start empty again, so their layout follows what collection
taught us. A platform's file (``fiverr.sqlite`` ...) in the earnings root holds:

- ``versions``: the only place with page data. One row per version of an entity, keyed by
  (kind, the site's own id, observed_at). A new row is written only when the content
  changed; an unchanged observation moves last_seen_at of the latest version. A rare
  duplicate (two workers on one page) is harmless.
- ``entities``: every entity seen, by (kind, site id): first and last seen, and which
  version is the latest. An entity known only by its id (a gig on a listing card, a seller
  by name) has a row here and no version.
- ``links``: relations between entities (a review of a gig, a gig of a seller) and from an
  entity to a media file (target kind ``file``, key = URL).
- ``files``: media files downloaded by URL.
- ``queue``: every page URL once. A worker takes a ready page and moves its ready_at on by
  IN_WORK; there is no running state, owner or claim (Ars, 2026-12-07). A page that is done
  waits for its refresh time; a page that failed waits a retry pause; 'failed' is final.

A kind module returns what it saw as ``Seen`` and ``Link`` items (``records(data)``); it
writes no SQL. ``latest`` is a view of every entity's latest version, and each entity
kind gets a view of the same name (``gig``, ``seller`` ...). Times are ISO 8601 UTC.
There are no migrations: a database of another layout is refused and a new layout starts
from an empty file.
"""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import time

from . import instance

LAYOUT = 3  # PRAGMA user_version of this layout
# A taken page returns to the queue after this long if its worker never finished it.
IN_WORK = 600
# One retry rule for every page (Ars, 2026-12-06; ADR-0008): a failure waits 1 min, 5 min,
# 30 min, 2 h and 1 day; after the last pause the page is given up as 'failed'. A page the
# site says does not exist (HTTP 404/410, or a platform's own GONE_ERRORS such as a closed
# job) is final at once.
#
# Pages misbehave all the time on the network (Ars, 2026-12-07): a redirect elsewhere, an
# unknown layout, an odd status. None of them stops collection or retries forever: after the
# last pause the page is given up as 'failed' with its last error, and its incident keeps both
# URLs, the status, the body and the time for a parser fix.
RETRY_PAUSES = (60, 300, 1800, 7200, 86400)
GONE_STATUSES = (404, 410)
NAME = re.compile(r"^[a-z][a-z0-9_]*$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS entities (
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    version_at TEXT,
    content_hash TEXT,
    PRIMARY KEY(kind, key)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS versions (
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(kind, key, observed_at)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS links (
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    rel TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_key TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(kind, key, rel, target_kind, target_key)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS links_target ON links(target_kind, target_key);

CREATE TABLE IF NOT EXISTS files (
    url TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    path TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    content_type TEXT NOT NULL,
    downloaded_at TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS queue (
    url TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','done','failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    ready_at REAL NOT NULL,
    error TEXT,
    added_at TEXT NOT NULL,
    done_at TEXT
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS queue_ready ON queue(kind, ready_at) WHERE status<>'failed';

CREATE VIEW IF NOT EXISTS latest AS
SELECT e.kind, e.key, e.first_seen_at, e.last_seen_at, v.observed_at, v.data_json
FROM entities e LEFT JOIN versions v
    ON v.kind=e.kind AND v.key=e.key AND v.observed_at=e.version_at;
"""

TOUCH_ENTITY = """
INSERT INTO entities(kind,key,first_seen_at,last_seen_at) VALUES(?,?,?,?)
ON CONFLICT(kind,key) DO UPDATE SET
    first_seen_at=min(entities.first_seen_at, excluded.first_seen_at),
    last_seen_at=max(entities.last_seen_at, excluded.last_seen_at)
"""
TOUCH_VERSION = """
UPDATE versions SET last_seen_at=max(last_seen_at, ?) WHERE kind=? AND key=? AND observed_at=?
"""
ADD_VERSION = """
INSERT INTO versions(kind,key,observed_at,content_hash,data_json,last_seen_at)
VALUES(?,?,?,?,?,?)
ON CONFLICT(kind,key,observed_at) DO UPDATE SET
    content_hash=excluded.content_hash, data_json=excluded.data_json
"""
MARK_LATEST = """
UPDATE entities SET version_at=?, content_hash=?
WHERE kind=? AND key=? AND coalesce(version_at,'')<=?
"""
ADD_LINK = """
INSERT INTO links(kind,key,rel,target_kind,target_key,first_seen_at,last_seen_at)
VALUES(?,?,?,?,?,?,?)
ON CONFLICT(kind,key,rel,target_kind,target_key) DO UPDATE SET
    last_seen_at=max(links.last_seen_at, excluded.last_seen_at)
"""
ADD_FILE = """
INSERT INTO files(url,sha256,path,bytes,content_type,downloaded_at) VALUES(?,?,?,?,?,?)
ON CONFLICT(url) DO UPDATE SET sha256=excluded.sha256, path=excluded.path,
    bytes=excluded.bytes, content_type=excluded.content_type,
    downloaded_at=excluded.downloaded_at
"""
QUEUE_ADD = """
INSERT INTO queue(url,kind,status,attempts,ready_at,added_at) VALUES(?,?,'pending',0,?,?)
ON CONFLICT(url) DO NOTHING
"""
QUEUE_NEXT = """
SELECT url,kind,attempts FROM queue
WHERE kind=? AND status<>'failed' AND ready_at<=?
ORDER BY ready_at LIMIT 1
"""
QUEUE_TAKE = "UPDATE queue SET ready_at=? WHERE url=?"
QUEUE_WAKE = "UPDATE queue SET ready_at=min(ready_at, ?) WHERE url=? AND status<>'failed'"
QUEUE_DONE = """
UPDATE queue SET status='done',attempts=0,error=NULL,ready_at=?,done_at=? WHERE url=?
"""
QUEUE_FAIL = "UPDATE queue SET status=?,attempts=?,error=?,ready_at=? WHERE url=?"


@dataclass(frozen=True)
class Seen:
    """An entity seen on a page: its kind, the site's id and, when the page has it, data.

    data None means the page only names the entity (a card, a link); it is noted in
    entities without a version. once: data is kept only the first time the entity is seen
    (an Upwork search card: a job already in the database is skipped, Ars 2026-12-07).
    """

    kind: str
    key: object
    data: dict = None
    once: bool = False


@dataclass(frozen=True)
class Link:
    """kind/key relates to target_kind/target_key as rel (target_kind 'file': a media URL)."""

    kind: str
    key: object
    rel: str
    target_kind: str
    target_key: object


def utc(moment=None):
    return datetime.fromtimestamp(time.time() if moment is None else moment, timezone.utc)


def encode(value):
    return json.dumps(value, ensure_ascii=False)


def content_hash(value):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(text.encode("utf-8")).hexdigest()


def given_up(attempts):
    """True when this failed attempt was the last one: every pause has been waited."""
    return attempts > len(RETRY_PAUSES)


def retry_pause(attempts):
    """Pause before the next try after this many attempts (at least one)."""
    return RETRY_PAUSES[min(max(attempts, 1), len(RETRY_PAUSES)) - 1]


def connect(database, mode="rw"):
    return sqlite3.connect(
        Path(database).resolve().as_uri() + "?mode=" + mode, uri=True, timeout=60
    )


def prepare(database, kinds=()):
    """Create an empty database of this layout or open one; refuse any other content.

    kinds: entity kinds that get a view of their own name over ``latest``.
    """
    database = Path(database)
    instance.check_database(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    db = connect(database, "rwc")
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        tables = db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        if version != LAYOUT and (version or tables):
            raise ValueError(f"not a layout {LAYOUT} result database: {database}")
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        for kind in kinds:
            if not NAME.match(kind) or kind in ("latest", "entities", "versions", "links"):
                raise ValueError(f"invalid entity kind name: {kind}")
            db.execute(
                f'CREATE VIEW IF NOT EXISTS "{kind}" AS '
                f"SELECT key, first_seen_at, last_seen_at, observed_at, data_json "
                f"FROM latest WHERE kind='{kind}'"
            )
        db.execute(f"PRAGMA user_version={LAYOUT}")
        db.commit()
    finally:
        db.close()


@contextmanager
def transaction(database):
    db = connect(database)
    try:
        if db.execute("PRAGMA user_version").fetchone()[0] != LAYOUT:
            raise ValueError(f"not a layout {LAYOUT} result database: {database}")
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


def seen(db, kind, key, data, observed_at, once=False):
    """Note an entity; with data, add a version when it changed.

    Returns (new, versioned): the entity was not in the database before; a version was added.
    """
    key = str(key)
    latest = db.execute(
        "SELECT version_at, content_hash FROM entities WHERE kind=? AND key=?", (kind, key)
    ).fetchone()
    db.execute(TOUCH_ENTITY, (kind, key, observed_at, observed_at))
    if data is None or (once and latest is not None):
        return latest is None, False
    digest = content_hash(data)
    if latest is not None and latest[1] == digest:
        db.execute(TOUCH_VERSION, (observed_at, kind, key, latest[0]))
        return False, False
    db.execute(ADD_VERSION, (kind, key, observed_at, digest, encode(data), observed_at))
    db.execute(MARK_LATEST, (observed_at, digest, kind, key, observed_at))
    return latest is None, True


def link(db, item, observed_at):
    db.execute(
        ADD_LINK,
        (
            item.kind,
            str(item.key),
            item.rel,
            item.target_kind,
            str(item.target_key),
            observed_at,
            observed_at,
        ),
    )


def write(db, items, observed_at):
    """Save what a page saw; returns counts {seen, new, versions, links}.

    new counts entities the database did not have; their (kind, key) pairs are in
    the order they were seen in the returned "created" list.
    """
    counts = {"seen": 0, "new": 0, "versions": 0, "links": 0, "created": []}
    for item in items:
        if isinstance(item, Seen):
            counts["seen"] += 1
            new, versioned = seen(db, item.kind, item.key, item.data, observed_at, item.once)
            counts["versions"] += int(versioned)
            if new:
                counts["new"] += 1
                counts["created"].append((item.kind, str(item.key)))
        elif isinstance(item, Link):
            link(db, item, observed_at)
            counts["links"] += 1
        else:
            raise TypeError(f"not a Seen or Link: {item!r}")
    return counts


def saving(records):
    """save(db, data, observed_at) for a kind whose records(data) lists what its page saw."""

    def save(db, data, observed_at):
        return write(db, records(data), observed_at)

    return save


def save_file(db, url, digest, path, size, content_type, observed_at):
    db.execute(ADD_FILE, (url, digest, path, size, content_type, observed_at))


# The queue.


def queue_add(db, url, kind, now):
    """Queue a page not queued yet; 1 when it was new."""
    return db.execute(QUEUE_ADD, (url, kind, now, utc(now).isoformat())).rowcount


def queue_wake(db, url, kind, now):
    """Queue a page, or make a queued one ready now (a failed page stays failed)."""
    db.execute(QUEUE_ADD, (url, kind, now, utc(now).isoformat()))
    db.execute(QUEUE_WAKE, (now, url))


def queue_take(database, now, kinds):
    """The next ready page of these kinds, in this order; its ready_at moves on by IN_WORK."""
    with transaction(database) as db:
        for kind in kinds:
            row = db.execute(QUEUE_NEXT, (kind, now)).fetchone()
            if row is not None:
                db.execute(QUEUE_TAKE, (now + IN_WORK, row[0]))
                return {"url": row[0], "kind": row[1], "attempts": row[2]}
    return None


def queue_done(db, url, refresh_at, observed_at):
    db.execute(QUEUE_DONE, (refresh_at, observed_at, url))


def queue_later(database, url, ready_at):
    """Put a page back without spending an attempt (nothing reached the site)."""
    with transaction(database) as db:
        db.execute(QUEUE_TAKE, (ready_at, url))


def queue_fail(database, task, error, status, now):
    """A page that did not work: pending after a pause, or given up (404/410, last attempt).

    Returns the attempts made.
    """
    attempts = task["attempts"] + 1
    final = status in GONE_STATUSES or given_up(attempts)
    with transaction(database) as db:
        db.execute(
            QUEUE_FAIL,
            (
                "failed" if final else "pending",
                attempts,
                (error or "error")[:500],
                now + retry_pause(attempts),
                task["url"],
            ),
        )
    return attempts


def queue_next_ready(database, kinds):
    marks = ",".join("?" * len(kinds))
    with transaction(database) as db:
        return db.execute(
            f"SELECT min(ready_at) FROM queue WHERE status<>'failed' AND kind IN ({marks})",
            tuple(kinds),
        ).fetchone()[0]


def queue_counts(database):
    with transaction(database) as db:
        return dict(db.execute("SELECT status,count(*) FROM queue GROUP BY status").fetchall())
