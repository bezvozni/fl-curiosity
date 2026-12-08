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

from .clock import utc
from .database import LAYOUT, connect, prepare, reading, transaction
from .queue import GONE_STATUSES, IN_WORK, RETRY_PAUSES, given_up, retry_pause
from .records import Ref, Seen, Schema, flag, save_file, saving, unmapped, write

__all__ = (
    "GONE_STATUSES",
    "IN_WORK",
    "LAYOUT",
    "RETRY_PAUSES",
    "Ref",
    "Schema",
    "Seen",
    "connect",
    "flag",
    "given_up",
    "prepare",
    "reading",
    "retry_pause",
    "save_file",
    "saving",
    "transaction",
    "unmapped",
    "utc",
    "write",
)
