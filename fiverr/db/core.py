"""Fiverr result database v7: what every kind saves through.

Current state by Fiverr's ids plus snapshot journals; the schema is in schema_v7.sql and
each kind's own SQL and save_<kind>() live in its module in kinds/. Shared here: opening
the database, the transaction, journals, sellers, categories and media URLs. A database of
another version is refused: a new version starts from an empty file, older ones stay.
"""

from contextlib import contextmanager
from pathlib import Path
import sqlite3

from ... import instance
from ...snapshots import content_hash, encode, journal

VERSION = 7
SCHEMA = Path(__file__).with_name("schema_v7.sql")

# Journal table and key column per entity.
JOURNALS = {
    "gig": ("gig_snapshots", "gig_id"),
    "gig_card": ("gig_card_snapshots", "gig_id"),
    "seller": ("seller_snapshots", "username"),
    "review": ("review_snapshots", "review_id"),
    "portfolio_project": ("portfolio_project_snapshots", "project_id"),
    "portfolio": ("portfolio_snapshots", "username"),
}

UPSERT_SELLER_NAME = """
INSERT INTO sellers(username,seller_id,url,first_seen_at,last_seen_at) VALUES(?,?,?,?,?)
ON CONFLICT(username) DO UPDATE SET
    seller_id=coalesce(excluded.seller_id, sellers.seller_id),
    first_seen_at=min(sellers.first_seen_at, excluded.first_seen_at),
    last_seen_at=max(sellers.last_seen_at, excluded.last_seen_at)
"""

UPSERT_SELLER_DATA = """
INSERT INTO sellers(username,seller_id,url,data_json,content_hash,first_seen_at,observed_at,
    last_seen_at)
VALUES(?,?,?,?,?,?,?,?)
ON CONFLICT(username) DO UPDATE SET
    seller_id=coalesce(excluded.seller_id, sellers.seller_id),
    data_json=CASE WHEN sellers.observed_at > excluded.observed_at THEN sellers.data_json
        ELSE excluded.data_json END,
    content_hash=CASE WHEN sellers.observed_at > excluded.observed_at THEN sellers.content_hash
        ELSE excluded.content_hash END,
    observed_at=max(coalesce(sellers.observed_at, ''), excluded.observed_at),
    first_seen_at=min(sellers.first_seen_at, excluded.first_seen_at),
    last_seen_at=max(sellers.last_seen_at, excluded.last_seen_at)
"""

# A listing card or a profile adds a gig row without detail data; the gig page fills the rest.
UPSERT_GIG_STUB = """
INSERT INTO gigs(gig_id,url,seller_username,seller_id,title,category_id,sub_category_id,
    nested_sub_category_id,first_seen_at,last_seen_at)
VALUES(?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(gig_id) DO UPDATE SET
    seller_username=coalesce(gigs.seller_username, excluded.seller_username),
    seller_id=coalesce(gigs.seller_id, excluded.seller_id),
    title=coalesce(gigs.title, excluded.title),
    category_id=coalesce(gigs.category_id, excluded.category_id),
    sub_category_id=coalesce(gigs.sub_category_id, excluded.sub_category_id),
    nested_sub_category_id=coalesce(gigs.nested_sub_category_id, excluded.nested_sub_category_id),
    first_seen_at=min(gigs.first_seen_at, excluded.first_seen_at),
    last_seen_at=max(gigs.last_seen_at, excluded.last_seen_at)
"""

UPSERT_CATEGORY = """
INSERT INTO categories(category_id,parent_id,level,name,first_seen_at,last_seen_at)
VALUES(?,?,?,?,?,?)
ON CONFLICT(category_id) DO UPDATE SET
    parent_id=coalesce(excluded.parent_id, categories.parent_id),
    name=coalesce(excluded.name, categories.name),
    first_seen_at=min(categories.first_seen_at, excluded.first_seen_at),
    last_seen_at=max(categories.last_seen_at, excluded.last_seen_at)
"""

UPSERT_MEDIA = """
INSERT INTO media(owner_kind,owner_key,url,scope,source_path,first_seen_at,last_seen_at)
VALUES(?,?,?,?,?,?,?)
ON CONFLICT(owner_kind,owner_key,url) DO UPDATE SET
    first_seen_at=min(media.first_seen_at, excluded.first_seen_at),
    last_seen_at=max(media.last_seen_at, excluded.last_seen_at)
"""


def prepare(database):
    """Create an empty v7 database or open one; refuse any other content."""
    database = Path(database)
    instance.check_database(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(database.resolve().as_uri() + "?mode=rwc", uri=True, timeout=30)
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        tables = db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        if version != VERSION and (version or tables):
            raise ValueError(f"not a Fiverr v{VERSION} database: {database}")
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
            raise ValueError(f"not a Fiverr v{VERSION} database: {database}")
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


def snapshot(db, entity, key, data, observed_at):
    table, column = JOURNALS[entity]
    return journal(db, table, column, key, data, observed_at)


def seller_name(db, username, seller_id, observed_at):
    """A seller known by name (and maybe id) without profile data."""
    if not username:
        return None
    db.execute(
        UPSERT_SELLER_NAME,
        (username, seller_id, "https://www.fiverr.com/" + username, observed_at, observed_at),
    )
    return username


def seller_data(db, username, seller_id, data, observed_at):
    """Seller data from a gig page or a profile: current row plus a journal snapshot."""
    db.execute(
        UPSERT_SELLER_DATA,
        (
            username,
            seller_id,
            "https://www.fiverr.com/" + username,
            encode(data),
            content_hash(data),
            observed_at,
            observed_at,
            observed_at,
        ),
    )
    return snapshot(db, "seller", username, data, observed_at)


def gig_stub(db, gig_id, url, username, seller_id, title, category_ids, observed_at):
    """A gig known from a card or a profile: id, URL, seller, title and category ids."""
    db.execute(
        UPSERT_GIG_STUB,
        (gig_id, url, username, seller_id, title, *category_ids, observed_at, observed_at),
    )


def category(db, category_id, parent_id, level, name, observed_at):
    db.execute(
        UPSERT_CATEGORY, (int(category_id), parent_id, level, name, observed_at, observed_at)
    )


def media_urls(db, owner_kind, owner_key, references, observed_at):
    """Every referenced media URL once per owner; returns how many were given."""
    count = 0
    for reference in references:
        url = reference.get("url")
        if not isinstance(url, str) or not url:
            continue
        db.execute(
            UPSERT_MEDIA,
            (
                owner_kind,
                str(owner_key),
                url,
                reference.get("scope"),
                reference.get("source_path"),
                observed_at,
                observed_at,
            ),
        )
        count += 1
    return count
