"""Freelancehunt result database v2: what every kind saves through; current state by the
site's ids, plus snapshot journals.

The schema is in schema_v2.sql; each kind's own upsert and save_<kind>() live in its module
in kinds/, the shared parts (people, works, files, journals) here. Every write is an upsert of the
current row keyed by project_id, bid_id, login, work id or sha256, and for saved entities a
journal row that is added only when the content changes. The content hash leaves out the
observation time, so an unchanged page only moves last_seen_at. A database of another
version is refused: a new version starts from an empty file and old files stay untouched.
"""

import json
import sqlite3
from contextlib import contextmanager
from hashlib import file_digest, sha256
from pathlib import Path

from ... import instance
from ...paths import FREELANCEHUNT_DATA
from ..urls import login, profile

VERSION = 2
SCHEMA = Path(__file__).with_name("schema_v2.sql")
# Observation times differ on every fetch; they are kept in data_json but not hashed.
VOLATILE = frozenset({"observed_at"})
ROOT = FREELANCEHUNT_DATA

# Snapshot journals: (table, key column) per entity.
JOURNALS = {
    "project": ("project_snapshots", "project_id"),
    "bid": ("bid_snapshots", "bid_id"),
    "freelancer": ("freelancer_snapshots", "login"),
    "employer": ("employer_snapshots", "login"),
    "work": ("work_snapshots", "work_id"),
}
# All journal rows: a replayed save must not change this count.
JOURNAL_ROWS = "SELECT " + "+".join(
    f"(SELECT count(*) FROM {table})" for table, _ in JOURNALS.values()
)
# Columns naming a login, moved when a profile_id appears under a new login.
LOGIN_REFERENCES = {
    "freelancers": (("bids", "freelancer_login"), ("works", "freelancer_login")),
    "employers": (("project_employers", "employer_login"),),
}


# A profile seen as a link keeps any saved profile data and only moves last_seen_at.
UPSERT_PERSON_LINK = """
INSERT INTO {table}(login,url,name,first_seen_at,last_seen_at)
VALUES(:login,:url,:name,:observed_at,:observed_at)
ON CONFLICT(login) DO UPDATE SET
    name=coalesce({table}.name, excluded.name),
    last_seen_at=max({table}.last_seen_at, excluded.last_seen_at)
"""

UPSERT_PERSON_PROFILE = """
INSERT INTO {table}(login,profile_id,url,name,data_json,content_hash,
                    first_seen_at,observed_at,last_seen_at)
VALUES(:login,:profile_id,:url,:name,:data_json,:content_hash,
       :observed_at,:observed_at,:observed_at)
ON CONFLICT(login) DO UPDATE SET
    profile_id=coalesce(excluded.profile_id, {table}.profile_id), url=excluded.url,
    name=excluded.name, data_json=excluded.data_json, content_hash=excluded.content_hash,
    observed_at=excluded.observed_at,
    last_seen_at=max({table}.last_seen_at, excluded.last_seen_at)
WHERE {table}.observed_at IS NULL OR excluded.observed_at >= {table}.observed_at
"""


# A work seen in a list fills only what is still unknown.
UPSERT_WORK_LINK = """
INSERT INTO works(work_id,freelancer_login,project_id,bid_id,title,description,source_url,
                  first_seen_at,last_seen_at)
VALUES(:work_id,:freelancer_login,:project_id,:bid_id,:title,:description,:source_url,
       :observed_at,:observed_at)
ON CONFLICT(work_id) DO UPDATE SET
    freelancer_login=coalesce(works.freelancer_login, excluded.freelancer_login),
    project_id=coalesce(works.project_id, excluded.project_id),
    bid_id=coalesce(works.bid_id, excluded.bid_id),
    title=coalesce(works.title, excluded.title),
    description=coalesce(works.description, excluded.description),
    source_url=coalesce(works.source_url, excluded.source_url),
    last_seen_at=max(works.last_seen_at, excluded.last_seen_at)
"""


LATEST_SNAPSHOT = """
SELECT observed_at,content_hash FROM {table} WHERE {key}=?
ORDER BY observed_at DESC LIMIT 1
"""

TOUCH_SNAPSHOT = """
UPDATE {table} SET last_seen_at=max(last_seen_at, ?) WHERE {key}=? AND observed_at=?
"""

INSERT_SNAPSHOT = """
INSERT INTO {table}({key},observed_at,content_hash,data_json,last_seen_at)
VALUES(?,?,?,?,?)
ON CONFLICT({key},observed_at) DO UPDATE SET
    content_hash=excluded.content_hash, data_json=excluded.data_json,
    last_seen_at=excluded.last_seen_at
"""

UPSERT_FILE = """
INSERT INTO files(sha256,size_bytes,mime_type,local_path,first_seen_at,last_seen_at)
VALUES(?,?,?,?,?,?)
ON CONFLICT(sha256) DO UPDATE SET
    mime_type=coalesce(files.mime_type, excluded.mime_type),
    last_seen_at=max(files.last_seen_at, excluded.last_seen_at)
"""

UPSERT_FILE_URL = """
INSERT INTO file_urls(url,sha256,status,http_status,error,first_seen_at,last_seen_at)
VALUES(?,?,'downloaded',?,NULL,?,?)
ON CONFLICT(url,sha256) WHERE sha256 IS NOT NULL DO UPDATE SET
    http_status=excluded.http_status,
    last_seen_at=max(file_urls.last_seen_at, excluded.last_seen_at)
"""

UPSERT_FAILED_URL = """
INSERT INTO file_urls(url,sha256,status,http_status,error,first_seen_at,last_seen_at)
VALUES(?,NULL,'error',?,?,?,?)
ON CONFLICT(url) WHERE sha256 IS NULL DO UPDATE SET
    http_status=excluded.http_status, error=excluded.error,
    last_seen_at=max(file_urls.last_seen_at, excluded.last_seen_at)
"""

UPSERT_ATTACHMENT = """
INSERT INTO attachments(owner_kind,owner_key,url,role,original_name,first_seen_at,last_seen_at)
VALUES(?,?,?,?,?,?,?)
ON CONFLICT(owner_kind,owner_key,url) DO UPDATE SET
    role=coalesce(excluded.role, attachments.role),
    original_name=coalesce(excluded.original_name, attachments.original_name),
    last_seen_at=max(attachments.last_seen_at, excluded.last_seen_at)
"""

INSERT_LOGIN_CHANGE = """
INSERT INTO login_changes(role,profile_id,old_login,new_login,observed_at) VALUES(?,?,?,?,?)
ON CONFLICT(role,profile_id,old_login,new_login) DO NOTHING
"""


def encode(value):
    return json.dumps(value, ensure_ascii=False)


def stable(value):
    if isinstance(value, dict):
        return {key: stable(item) for key, item in value.items() if key not in VOLATILE}
    if isinstance(value, list):
        return [stable(item) for item in value]
    return value


def content_hash(value):
    text = json.dumps(stable(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(text.encode("utf-8")).hexdigest()


def positive_id(value, what):
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"Invalid {what} ID")
    return value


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
            raise ValueError(f"not a Freelancehunt v{VERSION} database: {database}")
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
            raise ValueError(f"not a Freelancehunt v{VERSION} database: {database}")
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


def journal(db, entity, key, data, observed_at):
    """Add a snapshot when the content changed; otherwise extend the latest one."""
    table, column = JOURNALS[entity]
    digest = content_hash(data)
    latest = db.execute(LATEST_SNAPSHOT.format(table=table, key=column), (key,)).fetchone()
    if latest is not None and latest[1] == digest:
        db.execute(TOUCH_SNAPSHOT.format(table=table, key=column), (observed_at, key, latest[0]))
        return False
    db.execute(
        INSERT_SNAPSHOT.format(table=table, key=column),
        (key, observed_at, digest, encode(data), observed_at),
    )
    return True


def link_person(db, role, url, name, observed_at):
    name_login = login(url, role)
    db.execute(
        UPSERT_PERSON_LINK.format(table=role + "s"),
        {
            "login": name_login,
            "url": profile(name_login, role),
            "name": name,
            "observed_at": observed_at,
        },
    )
    return name_login


def follow_login_change(db, role, name_login, profile_id, observed_at):
    """Move everything of an older login with the same profile_id to the new login."""
    if profile_id is None:
        return
    table = role + "s"
    snapshots = JOURNALS[role][0]
    rows = db.execute(
        f"SELECT login FROM {table} WHERE profile_id=? AND login<>?", (profile_id, name_login)
    ).fetchall()
    for (old,) in rows:
        db.execute(INSERT_LOGIN_CHANGE, (role, profile_id, old, name_login, observed_at))
        for other, column in LOGIN_REFERENCES[table]:
            db.execute(
                f"UPDATE OR IGNORE {other} SET {column}=? WHERE {column}=?", (name_login, old)
            )
            db.execute(f"DELETE FROM {other} WHERE {column}=?", (old,))
        db.execute(f"UPDATE OR IGNORE {snapshots} SET login=? WHERE login=?", (name_login, old))
        db.execute(f"DELETE FROM {snapshots} WHERE login=?", (old,))
        db.execute(f"DELETE FROM {table} WHERE login=?", (old,))


def save_person(db, role, data, name_login):
    observed = data["observed_at"]
    profile_id = data.get("profile_id")
    follow_login_change(db, role, name_login, profile_id, observed)
    db.execute(
        UPSERT_PERSON_PROFILE.format(table=role + "s"),
        {
            "login": name_login,
            "profile_id": profile_id,
            "url": profile(name_login, role),
            "name": data.get("name"),
            "data_json": encode(data),
            "content_hash": content_hash(data),
            "observed_at": observed,
        },
    )
    journal(db, role, name_login, data, observed)


def link_works(db, works, observed_at, *, freelancer=None, project_id=None, bid_id=None):
    for work in works:
        work_id = positive_id(work.get("source_work_id", work.get("work_id")), "work")
        owner = freelancer
        if owner is None and work.get("freelancer"):
            person = work["freelancer"]
            owner = link_person(db, "freelancer", person["url"], person.get("name"), observed_at)
        db.execute(
            UPSERT_WORK_LINK,
            {
                "work_id": work_id,
                "freelancer_login": owner,
                "project_id": project_id,
                "bid_id": work.get("bid_id", bid_id),
                "title": work.get("title") or None,
                "description": work.get("description"),
                "source_url": work.get("source_url"),
                "observed_at": observed_at,
            },
        )


def save_downloads(db, data, owner_kind, owner_key, root):
    observed = data["observed_at"]
    for item in data.get("downloads", []):
        url = item["url"]
        if item["status"] == "downloaded":
            path = (Path(root) / item["local_path"]).resolve()
            if not path.is_relative_to((Path(root) / "downloads").resolve()):
                raise ValueError("File outside downloads")
            with path.open("rb") as stream:
                digest = file_digest(stream, "sha256").hexdigest()
            if digest != item["sha256"] or path.stat().st_size != item["bytes"]:
                raise ValueError("Stored file differs from download")
            db.execute(
                UPSERT_FILE,
                (
                    digest,
                    item["bytes"],
                    item.get("mime_type"),
                    item["local_path"],
                    observed,
                    observed,
                ),
            )
            db.execute(UPSERT_FILE_URL, (url, digest, item.get("http_status"), observed, observed))
        else:
            db.execute(
                UPSERT_FAILED_URL,
                (url, item.get("http_status"), item.get("error"), observed, observed),
            )
        db.execute(
            UPSERT_ATTACHMENT,
            (
                owner_kind,
                str(owner_key),
                url,
                item.get("role"),
                item.get("original_name"),
                observed,
                observed,
            ),
        )


def attachment_snapshot(data):
    """What the owning row keeps of a file collection; the files are in their own tables."""
    snapshot = {
        key: data.get(key)
        for key in ("kind", "source_url", "source_id", "complete", "access", "scope", "issues")
    }
    snapshot["observed_at"] = data["observed_at"]
    files = [
        {
            "url": item["url"],
            "role": item.get("role"),
            "status": item["status"],
            "sha256": item.get("sha256"),
            "original_name": item.get("original_name"),
        }
        for item in data.get("downloads", [])
    ]
    snapshot["files"] = sorted(files, key=lambda item: (item["url"], item["sha256"] or ""))
    snapshot["references"] = data.get("references", [])
    return snapshot
