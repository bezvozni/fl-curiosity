"""The result database file: its shared tables, opening, layout check and transactions.

A platform's file holds the shared tables below (``files``, ``queue``, ``unmapped_field``)
and its own schema (``<platform>/db/schema.sql``). There are no migrations: a database of
another layout is refused and a new layout starts from an empty file.
"""

from contextlib import contextmanager
from pathlib import Path
import sqlite3

from .. import instance
from . import integrity, walk
from .records import IDENTITY, Schema

LAYOUT = 8  # PRAGMA user_version of this layout

# Older layouts that opening upgrades in place (none: 7 -> 8 added columns, issue #145).
UPGRADES = ()

SHARED = """
CREATE TABLE IF NOT EXISTS files (
    url TEXT PRIMARY KEY,            -- the media URL as the site gives it
    sha256 TEXT NOT NULL,            -- content hash; the file is <sha256>.<ext> beside the database
    path TEXT NOT NULL,              -- file name in the platform's files folder
    bytes INTEGER NOT NULL,
    content_type TEXT NOT NULL,
    downloaded_at TEXT NOT NULL      -- ISO 8601 UTC
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS files_sha256 ON files(sha256);

-- Where a downloaded file is (collector.offload, ADR-0018). One row per content: the same file
-- under several URLs is kept once. No row: the file is local, files.path in the files folder.
CREATE TABLE IF NOT EXISTS file_place (
    sha256 TEXT PRIMARY KEY,         -- files.sha256
    location TEXT NOT NULL CHECK(location IN ('local','outbox','cloud')),
                                     -- outbox: renamed for upload; cloud: uploaded
    path TEXT NOT NULL,              -- outbox and cloud: the placed path, the same in both,
                                     -- e.g. 'alice/gigs/logo-design-123/01-cover-0a1b2c3d.jpg'
    remote TEXT,                     -- cloud: the rclone folder of the site, e.g. gdrive:.../fiverr
    bytes INTEGER NOT NULL,
    placed_at TEXT NOT NULL          -- ISO 8601 UTC of the last change of location
) WITHOUT ROWID;

CREATE UNIQUE INDEX IF NOT EXISTS file_place_path ON file_place(path);

-- Every downloaded URL and where its file is now. path: local and outbox, relative to the
-- platform's files folder (downloads/<platform>); cloud, a full rclone path.
CREATE VIEW IF NOT EXISTS file_location AS
SELECT
    f.url,
    f.sha256,
    COALESCE(p.location, 'local') AS location,
    CASE p.location
        WHEN 'cloud' THEN p.remote || '/' || p.path
        WHEN 'outbox' THEN 'outbox/' || p.path
        ELSE f.path
    END AS path
FROM files AS f
LEFT JOIN file_place AS p ON p.sha256 = f.sha256;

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

-- Newest-first listings and the publication time each is covered down to (walk.py,
-- ADR-0019, 0021, 0023).
CREATE TABLE IF NOT EXISTS walk (
    listing TEXT PRIMARY KEY,        -- the listing's address without the page number
    covered_at TEXT,                 -- everything published before it was walked; NULL: first walk
    since_at TEXT,                   -- running walk: it ends at entries published before this
    newest_at TEXT,                  -- running walk: covered_at once it is over
    next_url TEXT,                   -- running walk: the page it reads next; NULL: none runs
    joins_at TEXT,                   -- running walk: next_url must show an entry at least this new
    rereads INTEGER NOT NULL DEFAULT 0,
                                     -- running walk: times next_url did not and was read again
    total INTEGER                    -- entries of the listing by the site's count (ADR-0023)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS unmapped_field (
    entity TEXT NOT NULL,            -- the table whose page had the field, e.g. 'seller'
    field TEXT NOT NULL,             -- the field's path in the page's data, e.g. 'buyer.cssTier'
    value_type TEXT NOT NULL,        -- 'text', 'integer', 'real', 'boolean', 'list', 'object'
    example TEXT,                    -- one value as text (scalars only, up to 200 characters)
    PRIMARY KEY(entity, field)
) WITHOUT ROWID;
"""


def connect(database, mode="rw"):
    db = sqlite3.connect(Path(database).resolve().as_uri() + "?mode=" + mode, uri=True, timeout=60)
    db.execute("PRAGMA foreign_keys=ON")
    return db


@contextmanager
def reading(database):
    """A connection for queries only: no write lock is taken."""
    db = connect(database)
    try:
        yield db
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
        walk.upgrade(db)
        current_views(db)
        integrity.install(db, rules)
        db.execute(f"PRAGMA user_version={LAYOUT}")
        db.commit()
    finally:
        db.close()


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
