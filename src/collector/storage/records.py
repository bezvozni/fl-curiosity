"""Writing what a page saw: entities with versions, lists, lookup rows, files.

A kind module returns ``Ref`` and ``Seen`` items (``records(data)``) and writes no SQL;
``write`` turns them into rows of the platform's tables (see the package docstring).
"""

from dataclasses import dataclass
from hashlib import sha256
import json
import re

NAME = re.compile(r"^[a-z][a-z0-9_]*$")

IDENTITY = ("first_seen_at", "last_seen_at", "current_version_id")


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
    row: dict | None = None
    lists: dict | None = None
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


def flag(value):
    """A yes/no column: 1 or 0; None (not shown) stays None."""
    return None if value is None else int(bool(value))


def content_hash(value):
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(text.encode("utf-8")).hexdigest()


SCHEMAS: dict[str, "Schema"] = {}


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
            # (storage/integrity.py) judge whole.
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
    seen_count = new_count = versions = 0
    created = []
    for item in items:
        if isinstance(item, Ref):
            upsert(db, schema, item, observed_at)
        elif isinstance(item, Seen):
            seen_count += 1
            new, versioned = seen(db, schema, item, observed_at)
            versions += int(versioned)
            if new:
                new_count += 1
                created.append((item.table, str(item.key)))
        else:
            raise TypeError(f"not a Ref or Seen: {item!r}")
    return {"seen": seen_count, "new": new_count, "versions": versions, "created": created}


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


ADD_FILE = """
INSERT INTO files(url,sha256,path,bytes,content_type,downloaded_at) VALUES(?,?,?,?,?,?)
ON CONFLICT(url) DO UPDATE SET sha256=excluded.sha256, path=excluded.path,
    bytes=excluded.bytes, content_type=excluded.content_type,
    downloaded_at=excluded.downloaded_at
"""


def save_file(db, url, digest, path, size, content_type, observed_at):
    db.execute(ADD_FILE, (url, digest, path, size, content_type, observed_at))
