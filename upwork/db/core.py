"""Upwork result database v2: what every kind saves through.

Current state by Upwork's job id plus snapshot journals; the schema is in schema_v2.sql and
each kind's own SQL and save_<kind>() live in its module in kinds/. Shared here: opening the
database, the transaction and the journals. A database of another version is refused: a new
version starts from an empty file, older ones stay untouched.
"""

from contextlib import contextmanager
from pathlib import Path
import sqlite3

from ... import instance
from ...snapshots import journal

VERSION = 2
SCHEMA = Path(__file__).with_name("schema_v2.sql")

# Journal table and key column per entity.
JOURNALS = {
    "job": ("job_snapshots", "job_id"),
    "job_card": ("job_card_snapshots", "job_id"),
}


def prepare(database):
    """Create an empty v2 database or open one; refuse any other content."""
    database = Path(database)
    instance.check_database(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(database.resolve().as_uri() + "?mode=rwc", uri=True, timeout=30)
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        tables = db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        if version != VERSION and (version or tables):
            raise ValueError(f"not an Upwork v{VERSION} database: {database}")
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA.read_text(encoding="utf-8"))
        db.execute(f"PRAGMA user_version={VERSION}")
    finally:
        db.close()


@contextmanager
def transaction(database):
    db = sqlite3.connect(Path(database).resolve().as_uri() + "?mode=rw", uri=True, timeout=30)
    try:
        if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
            raise ValueError(f"not an Upwork v{VERSION} database: {database}")
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


def snapshot(db, entity, key, data, observed_at):
    table, column = JOURNALS[entity]
    return journal(db, table, column, key, data, observed_at)
