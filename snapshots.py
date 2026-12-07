"""Snapshot journals for result databases keyed by the site's own ids.

A journal table <entity>_snapshots has columns (<key>, observed_at, content_hash, data_json,
last_seen_at) with PRIMARY KEY(<key>, observed_at). A row is added only when the content
changes; an unchanged observation moves last_seen_at of the latest row. The hash leaves out
the observation time. Upwork v2 uses this module (Fiverr moved to results.py); Freelancehunt v2 has the same rule in
freelancehunt/db/core.py and can move here.
"""

from hashlib import sha256
import json

# Observation times differ on every fetch; they are kept in data_json but not hashed.
VOLATILE = frozenset({"observed_at"})

LATEST = (
    "SELECT observed_at, content_hash FROM {table} WHERE {key}=? ORDER BY observed_at DESC LIMIT 1"
)
TOUCH = "UPDATE {table} SET last_seen_at=max(last_seen_at, ?) WHERE {key}=? AND observed_at=?"
INSERT = """
INSERT INTO {table}({key},observed_at,content_hash,data_json,last_seen_at)
VALUES(?,?,?,?,?)
ON CONFLICT({key},observed_at) DO UPDATE SET
    content_hash=excluded.content_hash, data_json=excluded.data_json,
    last_seen_at=excluded.last_seen_at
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


def journal(db, table, key_column, key, data, observed_at):
    """Add a snapshot when the content changed since the latest one; True when added.

    An observation older than the latest snapshot (a replay of an old archive after newer
    pages) is added as its own row when its content differs, so history stays complete.
    """
    digest = content_hash(data)
    latest = db.execute(LATEST.format(table=table, key=key_column), (key,)).fetchone()
    if latest is not None and latest[1] == digest:
        db.execute(TOUCH.format(table=table, key=key_column), (observed_at, key, latest[0]))
        return False
    db.execute(
        INSERT.format(table=table, key=key_column),
        (key, observed_at, digest, encode(data), observed_at),
    )
    return True
