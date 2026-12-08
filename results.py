"""One result database per platform: relational tables of the site's entities, with versions.

Ars, 2026-12-07: the databases are read by people and by SQL agents looking for work, so every
fact has a typed column with a plain name; no JSON blobs (issue #123, ADR-0011). A platform's
file (``fiverr.sqlite`` ...) in the earnings root holds its own schema (``<platform>/db/
schema.sql``) on this shared layout:

- an entity (a gig, a seller, a job) is two tables: ``X`` - one row per site id (the primary
  key), first_seen_at, last_seen_at and current_version_id - and ``X_version`` - one row per
  version with every field as a column. A new version is written only when the content
  changed (content_hash); an unchanged observation moves last_seen_at of the current
  version. A rare duplicate (two workers on one page) is harmless (Ars, 2026-12-07);
- lists of a version (packages, tags, skills ...) are tables keyed by version_id;
- an entity known only by its id (a gig on a listing card) has a row in ``X`` and no version;
- a table ``X`` without ``X_version`` keeps one row per id, written once (an Upwork search
  card: a job already in the database is skipped, Ars 2026-12-07);
- lookup tables (categories, skills, countries) are upserted by their primary key;
- foreign keys are declared and enforced: a referenced entity gets its id row first;
- ``X_current`` is a view with one row per id and its current version;
- ``files``: media downloaded by URL; ``queue``: every page URL once. A worker takes a ready
  page and moves its ready_at on by IN_WORK; there is no running state, owner or claim (Ars,
  2026-12-07). A done page waits for its refresh; a failed one a retry pause; 'failed' and 'gone' are final.

A kind module returns what its page saw as ``Ref`` and ``Seen`` items (``records(data)``); it
writes no SQL. Money is integer cents with a currency code, times ISO 8601 UTC text. There are
no migrations: a database of another layout is refused; a new layout starts from an empty file.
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

from . import instance, integrity

LAYOUT = 8  # PRAGMA user_version of this layout
# Older layouts that opening upgrades in place (none: 7 -> 8 added columns, issue #145).
UPGRADES = ()
# A taken page returns to the queue after this long if its worker never finished it.
IN_WORK = 600
# One retry rule for every page (Ars, 2026-12-06; ADR-0008): a failure waits 1 min, 5 min,
# 30 min, 2 h and 1 day; after the last pause the page is given up as 'failed'. A page the
# site says does not exist (HTTP 404/410) is 'gone' at once: removed on the site, not a fault.
#
# Pages misbehave all the time on the network (Ars, 2026-12-07): a redirect elsewhere, an
# unknown layout, an odd status. None of them stops collection or retries forever: after the
# last pause the page is given up as 'failed' with its last error, and its incident keeps both
# URLs, the status, the body and the time for a parser fix.
RETRY_PAUSES = (60, 300, 1800, 7200, 86400)
GONE_STATUSES = (404, 410)
NAME = re.compile(r"^[a-z][a-z0-9_]*$")

SHARED = """
CREATE TABLE IF NOT EXISTS files (
    url TEXT PRIMARY KEY,            -- the media URL as the site gives it
    sha256 TEXT NOT NULL,            -- content hash; the file is <sha256>.<ext> beside the database
    path TEXT NOT NULL,              -- file name in the platform's files folder
    bytes INTEGER NOT NULL,
    content_type TEXT NOT NULL,
    downloaded_at TEXT NOT NULL      -- ISO 8601 UTC
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS queue (
    url TEXT PRIMARY KEY,            -- a page to collect
    kind TEXT NOT NULL,              -- the page kind (kinds/<kind>.py)
    status TEXT NOT NULL CHECK(status IN ('pending','done','failed','gone')),
                                     -- failed: given up after every retry; gone: 404/410
    attempts INTEGER NOT NULL DEFAULT 0,
    ready_at REAL NOT NULL,          -- unix seconds (not ISO: the queue's own clock) when the
                                     -- page may be taken; a page never read again is ~2126
    error TEXT,                      -- the last error of a pending or failed page
    added_at TEXT NOT NULL,
    done_at TEXT
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS queue_ready ON queue(kind, ready_at) WHERE status IN ('pending','done');
-- Pages never collected yet: the queue takes them before refreshes of the same kind.
CREATE INDEX IF NOT EXISTS queue_new ON queue(kind, ready_at)
    WHERE status='pending' AND done_at IS NULL;

CREATE TABLE IF NOT EXISTS unmapped_field (
    entity TEXT NOT NULL,            -- the table whose page had the field, e.g. 'seller'
    field TEXT NOT NULL,             -- the field's path in the page's data, e.g. 'buyer.cssTier'
    value_type TEXT NOT NULL,        -- 'text', 'integer', 'real', 'boolean', 'list', 'object'
    example TEXT,                    -- one value as text (scalars only, up to 200 characters)
    PRIMARY KEY(entity, field)
) WITHOUT ROWID;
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
QUEUE_NEW = """
SELECT url,kind,attempts FROM queue
WHERE kind=? AND status='pending' AND done_at IS NULL AND ready_at<=?
ORDER BY ready_at LIMIT 1
"""
QUEUE_NEXT = """
SELECT url,kind,attempts FROM queue
WHERE kind=? AND status IN ('pending','done') AND ready_at<=?
ORDER BY ready_at LIMIT 1
"""
QUEUE_TAKE = "UPDATE queue SET ready_at=? WHERE url=?"
QUEUE_WAKE = (
    "UPDATE queue SET ready_at=min(ready_at, ?) WHERE url=? AND status IN ('pending','done')"
)
QUEUE_REST = (
    "UPDATE queue SET ready_at=max(ready_at, ?2)"
    " WHERE url >= ?1 AND url < ?1 || char(1114111) AND status IN ('pending','done')"
)
QUEUE_DUE = (
    "UPDATE queue SET ready_at=min(ready_at, ?2)"
    " WHERE url >= ?1 AND url < ?1 || char(1114111) AND status IN ('pending','done')"
)
QUEUE_DONE = """
UPDATE queue SET status='done',attempts=0,error=NULL,ready_at=?,done_at=? WHERE url=?
"""
QUEUE_REVIVE = """
UPDATE queue SET status='pending',attempts=0,ready_at=? WHERE url=? AND status IN ('failed','gone')
"""
QUEUE_FAIL = "UPDATE queue SET status=?,attempts=?,error=?,ready_at=? WHERE url=?"


@dataclass(frozen=True)
class Ref:
    """A row of a lookup table (a category, a skill, a country), upserted by its primary key.

    A column given as None keeps the value the table already has.
    """

    table: str
    row: dict


@dataclass(frozen=True)
class Seen:
    """An entity seen on a page: its table, the site's id and, when the page has them, fields.

    row: the columns of ``<table>_version`` (or of ``<table>`` itself when it has no version
    table); lists: ``{list table: [rows]}`` of that version. row None means the page only names
    the entity. once: fields are kept only the first time the entity is seen.
    """

    table: str
    key: object
    row: dict = None
    lists: dict = None
    once: bool = False


@dataclass
class Table:
    name: str
    columns: tuple
    key: tuple  # primary key columns
    references: dict  # column -> (table, column)


class Schema:
    """The tables of an open database, read from SQLite itself."""

    def __init__(self, db):
        self.tables = {}
        names = db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        for (name,) in names:
            info = db.execute(f'PRAGMA table_info("{name}")').fetchall()
            columns = tuple(row[1] for row in info)
            key = tuple(row[1] for row in sorted(info, key=lambda row: row[5]) if row[5])
            references = {
                row[3]: (row[2], row[4])
                for row in db.execute(f'PRAGMA foreign_key_list("{name}")').fetchall()
            }
            self.tables[name] = Table(name, columns, key, references)

    def entity(self, name):
        table = self.tables.get(name)
        if table is None or len(table.key) != 1:
            raise ValueError(f"not an entity table: {name}")
        return table

    def is_entity(self, name):
        table = self.tables.get(name)
        return table is not None and "first_seen_at" in table.columns


def utc(moment=None):
    return datetime.fromtimestamp(time.time() if moment is None else moment, timezone.utc)


def flag(value):
    """A yes/no column: 1 or 0; None (not shown) stays None."""
    return None if value is None else int(bool(value))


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
    db = sqlite3.connect(Path(database).resolve().as_uri() + "?mode=" + mode, uri=True, timeout=60)
    db.execute("PRAGMA foreign_keys=ON")
    return db


def current_views(db):
    """X_current for every entity X with X_version (one row per id, its current version),
    and the indexes of X and X_version: by time, and by key and time."""
    schema = Schema(db)
    for name, table in schema.tables.items():
        version = schema.tables.get(name + "_version")
        if version is None or not schema.is_entity(name):
            continue
        key = table.key[0]
        fields = [
            f'v."{column}"'
            for column in version.columns
            if column not in (key, "version_id", "observed_at", "last_seen_at")
        ]
        extra = [f't."{column}"' for column in table.columns if column not in IDENTITY]
        db.execute(
            f'CREATE VIEW IF NOT EXISTS "{name}_current" AS SELECT '
            + ", ".join(
                [f't."{key}"', *extra[1:], "t.first_seen_at", "t.last_seen_at"]
                + ["v.version_id", "v.observed_at AS version_at", *fields]
            )
            + f' FROM "{name}" t LEFT JOIN "{name}_version" v ON v.version_id=t.current_version_id'
        )
        # "What changed in the last hour": new versions by time, entities by last sighting.
        db.execute(
            f'CREATE INDEX IF NOT EXISTS "{name}_version_observed" '
            f'ON "{name}_version"(observed_at)'
        )
        db.execute(f'CREATE INDEX IF NOT EXISTS "{name}_last_seen" ON "{name}"(last_seen_at)')
        # One record's history ("has it an earlier version?"), unless the schema has one.
        if key in version.columns and not has_index(db, name + "_version", (key, "observed_at")):
            db.execute(
                f'CREATE INDEX IF NOT EXISTS "{name}_version_key" '
                f'ON "{name}_version"("{key}", observed_at)'
            )


def has_index(db, table, columns):
    """Whether an index of this table starts with these columns, in this order."""
    for row in db.execute(f'PRAGMA index_list("{table}")').fetchall():
        names = [info[2] for info in db.execute(f'PRAGMA index_info("{row[1]}")').fetchall()]
        if tuple(names[: len(columns)]) == tuple(columns):
            return True
    return False


def prepare(database, schema, rules=()):
    """Create an empty database with this platform schema (SQL text) or open one of it.

    rules (integrity.Rule): what a row must satisfy to be written; they replace the rules the
    database had, so a changed rule needs no new layout.
    """
    database = Path(database)
    instance.check_database(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    db = connect(database, "rwc")
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        tables = db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        if version not in (LAYOUT, *UPGRADES) and (version or tables):
            raise ValueError(f"not a layout {LAYOUT} result database: {database}")
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SHARED + schema)
        current_views(db)
        integrity.install(db, rules)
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


IDENTITY = ("first_seen_at", "last_seen_at", "current_version_id")
SCHEMAS = {}


def schema_of(db):
    path = db.execute("PRAGMA database_list").fetchone()[2]
    if path not in SCHEMAS:
        SCHEMAS[path] = Schema(db)
    return SCHEMAS[path]


def insert(db, table, row):
    columns = list(row)
    marks = ",".join("?" * len(columns))
    names = ",".join(f'"{column}"' for column in columns)
    return db.execute(
        f'INSERT INTO "{table}"({names}) VALUES({marks})', [row[c] for c in columns]
    ).lastrowid


def referenced(db, schema, table, row, observed_at):
    """Give every entity or lookup row this row refers to its id row, so the keys hold."""
    for column, (target, target_column) in schema.tables[table].references.items():
        value = row.get(column)
        if value is None or target.endswith("_version"):
            continue
        if schema.is_entity(target):
            db.execute(
                f'INSERT OR IGNORE INTO "{target}"("{target_column}",first_seen_at,last_seen_at)'
                " VALUES(?,?,?)",
                (value, observed_at, observed_at),
            )
        else:
            db.execute(f'INSERT OR IGNORE INTO "{target}"("{target_column}") VALUES(?)', (value,))


def upsert(db, schema, item, observed_at):
    table = schema.tables[item.table]
    referenced(db, schema, item.table, item.row, observed_at)
    columns = list(item.row)
    names = ",".join(f'"{column}"' for column in columns)
    keys = ",".join(f'"{column}"' for column in table.key)
    updates = ",".join(
        f'"{c}"=coalesce(excluded."{c}","{item.table}"."{c}")'
        for c in columns
        if c not in table.key
    )
    db.execute(
        f'INSERT INTO "{item.table}"({names}) VALUES({",".join("?" * len(columns))}) '
        f"ON CONFLICT({keys}) DO " + (f"UPDATE SET {updates}" if updates else "NOTHING"),
        [item.row[c] for c in columns],
    )


def seen(db, schema, item, observed_at):
    """Note an entity; with fields, add a version when they changed.

    Returns (new, versioned): the entity was not in the database before; a version was added.
    """
    table = schema.entity(item.table)
    key = table.key[0]
    current = db.execute(
        (
            f'SELECT current_version_id FROM "{item.table}" WHERE "{key}"=?'
            if "current_version_id" in table.columns
            else f'SELECT NULL FROM "{item.table}" WHERE "{key}"=?'
        ),
        (item.key,),
    ).fetchone()
    new = current is None
    version_table = item.table + "_version"
    if new:
        referenced(db, schema, item.table, {key: item.key}, observed_at)
        first = {key: item.key, "first_seen_at": observed_at, "last_seen_at": observed_at}
        if item.row is not None and version_table not in schema.tables:
            # A table without history gets its fields with its id, in one row the rules
            # (integrity.py) judge whole.
            referenced(db, schema, item.table, item.row, observed_at)
            insert(db, item.table, {**first, **item.row})
            return new, True
        insert(db, item.table, first)
    else:
        db.execute(
            f'UPDATE "{item.table}" SET last_seen_at=max(last_seen_at,?) WHERE "{key}"=?',
            (observed_at, item.key),
        )
    if item.row is None or (item.once and not new):
        return new, False
    if version_table not in schema.tables:
        # No history: the row is overwritten, and counts as changed only when it differs.
        names = ",".join(f'"{column}"' for column in item.row)
        before = db.execute(
            f'SELECT {names} FROM "{item.table}" WHERE "{key}"=?', (item.key,)
        ).fetchone()
        if not new and before is not None and tuple(before) == tuple(item.row.values()):
            return new, False
        referenced(db, schema, item.table, item.row, observed_at)
        assignments = ",".join(f'"{column}"=?' for column in item.row)
        db.execute(
            f'UPDATE "{item.table}" SET {assignments} WHERE "{key}"=?',
            [*item.row.values(), item.key],
        )
        return new, True
    lists = item.lists or {}
    digest = content_hash({"row": item.row, "lists": lists})
    if current is not None and current[0] is not None:
        last = db.execute(
            f'SELECT content_hash FROM "{version_table}" WHERE version_id=?', (current[0],)
        ).fetchone()
        if last is not None and last[0] == digest:
            db.execute(
                f'UPDATE "{version_table}" SET last_seen_at=max(last_seen_at,?) WHERE version_id=?',
                (observed_at, current[0]),
            )
            return new, False
    referenced(db, schema, version_table, item.row, observed_at)
    version_id = insert(
        db,
        version_table,
        {
            key: item.key,
            "observed_at": observed_at,
            "last_seen_at": observed_at,
            "content_hash": digest,
            **item.row,
        },
    )
    for list_table, rows in lists.items():
        for row in rows:
            referenced(db, schema, list_table, row, observed_at)
            insert(db, list_table, {"version_id": version_id, **row})
    db.execute(
        f'UPDATE "{item.table}" SET current_version_id=? WHERE "{key}"=?', (version_id, item.key)
    )
    return new, True


def write(db, items, observed_at):
    """Save what a page saw; returns counts {seen, new, versions, created}.

    new counts entities the database did not have; their (table, key) pairs are in the
    order they were seen in the returned "created" list.
    """
    schema = schema_of(db)
    counts = {"seen": 0, "new": 0, "versions": 0, "created": []}
    for item in items:
        if isinstance(item, Ref):
            upsert(db, schema, item, observed_at)
        elif isinstance(item, Seen):
            counts["seen"] += 1
            new, versioned = seen(db, schema, item, observed_at)
            counts["versions"] += int(versioned)
            if new:
                counts["new"] += 1
                counts["created"].append((item.table, str(item.key)))
        else:
            raise TypeError(f"not a Ref or Seen: {item!r}")
    return counts


def value_type(value):
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "real"
    if isinstance(value, str):
        return "text"
    return "list" if isinstance(value, list) else "object"


def unmapped(entity, fields):
    """Ref rows of unmapped_field for {path: value} that a page had and no column takes.

    The database keeps facts in typed columns only (ADR-0012): a field without a column is
    named here for a parser fix, never stored as JSON. Empty values are left out.
    """
    refs = []
    for path, value in sorted(fields.items()):
        if value in (None, "", [], {}):
            continue
        kind = value_type(value)
        example = str(value)[:200] if kind not in ("list", "object") else None
        refs.append(
            Ref(
                "unmapped_field",
                {"entity": entity, "field": path, "value_type": kind, "example": example},
            )
        )
    return refs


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


def queue_revive(db, url, now):
    """Make a given-up page pending and ready now, its attempts counted from zero."""
    db.execute(QUEUE_REVIVE, (now, url))


def queue_rest(db, prefix, until):
    """Queued pages not wanted until then (a filter with no gigs, all its pages): every one
    whose URL starts with prefix waits; nothing else changes."""
    db.execute(QUEUE_REST, (prefix, until))


def queue_due(db, prefix, until):
    """Queued pages wanted again (a filter that has gigs again): every one whose URL starts
    with prefix is ready no later than then."""
    db.execute(QUEUE_DUE, (prefix, until))


def queue_take(database, now, kinds):
    """The next ready page of these kinds, in this order; its ready_at moves on by IN_WORK.

    Within a kind, a page never collected yet goes before refreshes and retries of collected
    ones (issue #141: a new job must not wait behind re-reads).
    """
    with transaction(database) as db:
        for kind in kinds:
            row = db.execute(QUEUE_NEW, (kind, now)).fetchone()
            if row is None:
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


def queue_fail(database, task, error, status, now, instead=None, *, keep=False):
    """A page that did not work: pending after a pause, or given up (404/410, last attempt).

    instead(db) runs in the same transaction when the page is given up (not gone), so what
    replaces the page is queued together with its failure. keep: a page collection starts
    from (a seed) is never given up; after the last pause it is tried again at that pause
    (issue #148: a dead seed stops a platform's discovery). Returns the attempts made.
    """
    attempts = task["attempts"] + 1
    final = not keep and (status in GONE_STATUSES or given_up(attempts))
    with transaction(database) as db:
        db.execute(
            QUEUE_FAIL,
            (
                "pending" if not final else "gone" if status in GONE_STATUSES else "failed",
                attempts,
                (error or "error")[:500],
                now + retry_pause(attempts),
                task["url"],
            ),
        )
        if final and status not in GONE_STATUSES and instead is not None:
            instead(db)
    return attempts


@contextmanager
def reading(database):
    """A connection for queries only: no write lock is taken."""
    db = connect(database)
    try:
        yield db
    finally:
        db.close()


def queue_next_ready(database, kinds):
    marks = ",".join("?" * len(kinds))
    with reading(database) as db:
        return db.execute(
            f"SELECT min(ready_at) FROM queue WHERE status IN ('pending','done') AND kind IN ({marks})",
            tuple(kinds),
        ).fetchone()[0]


def queue_counts(database):
    with reading(database) as db:
        return dict(db.execute("SELECT status,count(*) FROM queue GROUP BY status").fetchall())
