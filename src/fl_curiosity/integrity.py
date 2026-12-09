"""Correctness and completeness of a result database: rules on write, checks over the data.

Ars, 2026-12-08: the databases must be guaranteed correct and whole. Two layers:

- rules (``Rule``): what a row must satisfy to be written at all, e.g. an available Upwork
  job has a title, a rating is within 0..5, a price is not negative. Each rule is a trigger
  on its table (``rule_<table>_<name>``) that aborts the write; the page's transaction is
  rolled back, the collector keeps the page as an incident (its body, the rule's name) and
  goes on to the next page, and after the last retry the page is given up as 'failed' - the
  rule for unexpected pages (Ars, 2026-12-07). A rule reads like an SQL CHECK: it holds when
  its condition is true or NULL. Rules are installed at every start (dropped and created
  again), so a database of the same layout gets new rules without a migration;
- checks (``Check``): what a database as a whole should have, e.g. every review a gig page
  reports is in the database, every job a search showed got its job page read. A check is a
  query whose rows are the problems; it is a measure, not a block: collection is not stopped.

``report(database, rules, checks)`` runs both over a database, read-only, with the checks
every platform shares: SQLite's own integrity and foreign keys, a version that is not its
entity's, columns no row ever filled (a parser that lost a field), fields without a column
(unmapped_field) and pages given up or retrying in the queue. The collector writes it to
``integrity.json`` beside status.json (collector.INTEGRITY_SECONDS); by hand:

    python -X utf8 -B run.py --module fl_curiosity.integrity --platform fiverr
"""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
import time

EXAMPLES = 5  # problem rows a report shows per finding
FILLED_MIN_ROWS = 100  # a table with fewer rows is not judged for never-filled columns
QUEUE_LIMIT = 20  # error groups of the queue a report lists


@dataclass(frozen=True)
class Rule:
    """A row of ``table`` must satisfy ``condition`` (SQL over its column names) to be written.

    name: short and unique within the table; it is the error a rejected page reports.
    """

    table: str
    name: str
    condition: str


@dataclass(frozen=True)
class Check:
    """A query over a whole database whose rows are problems; ``meaning`` says what one is."""

    name: str
    query: str
    meaning: str


def trigger_name(rule):
    return f"rule_{rule.table}_{rule.name}"


def install(db, rules):
    """Replace the rule triggers of this database with these rules (inside a transaction)."""
    old = db.execute(
        "SELECT name FROM sqlite_master WHERE type='trigger' AND name LIKE 'rule\\_%' ESCAPE '\\'"
    ).fetchall()
    for (name,) in old:
        db.execute(f'DROP TRIGGER "{name}"')
    for rule in rules:
        columns = [row[1] for row in db.execute(f'PRAGMA table_info("{rule.table}")')]
        if not columns:
            raise ValueError(f"rule {rule.name}: no table {rule.table}")
        row = ", ".join(f'NEW."{column}" AS "{column}"' for column in columns)
        message = f"rule {rule.table}.{rule.name}"
        for event in ("INSERT", "UPDATE"):
            db.execute(
                f'CREATE TRIGGER "{trigger_name(rule)}_{event.lower()}" '
                f'BEFORE {event} ON "{rule.table}" '
                f"WHEN EXISTS (SELECT 1 FROM (SELECT {row}) WHERE NOT ({rule.condition})) "
                f"BEGIN SELECT RAISE(ABORT, '{message}'); END"
            )


def connect_read_only(database):
    uri = Path(database).resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True, timeout=60)
    db.execute("PRAGMA query_only=ON")
    return db


def finding(db, name, query, meaning, params=(), *, kind="gap"):
    """{name, kind, meaning, count, examples}: the rows of query are the problems.

    kind: 'broken' - the database is wrong (a damaged file, a key or a rule broken);
    'gap' - something is missing or unread: a measure of completeness, not an error by itself.
    """
    cursor = db.execute(f"SELECT count(*) FROM ({query})", params)
    count = cursor.fetchone()[0]
    examples = []
    if count:
        cursor = db.execute(f"SELECT * FROM ({query}) LIMIT {EXAMPLES}", params)
        columns = [column[0] for column in cursor.description]
        examples = [dict(zip(columns, row)) for row in cursor.fetchall()]
    return {"name": name, "kind": kind, "meaning": meaning, "count": count, "examples": examples}


def tables(db):
    rows = db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        " ORDER BY name"
    ).fetchall()
    return [name for (name,) in rows]


def columns_of(db, table):
    return [(row[1], row[3], row[5]) for row in db.execute(f'PRAGMA table_info("{table}")')]


def sqlite_integrity(db, quick):
    rows = [
        row[0] for row in db.execute("PRAGMA quick_check" if quick else "PRAGMA integrity_check")
    ]
    problems = [] if rows == ["ok"] else rows
    return {
        "name": "sqlite_integrity",
        "kind": "broken",
        "meaning": "SQLite's own check of the file: a damaged page or index",
        "count": len(problems),
        "examples": [{"problem": text} for text in problems[:EXAMPLES]],
    }


def foreign_keys(db):
    rows = db.execute("PRAGMA foreign_key_check").fetchall()
    return {
        "name": "foreign_keys",
        "kind": "broken",
        "meaning": "a row refers to an id its table does not have",
        "count": len(rows),
        "examples": [
            {"table": table, "rowid": rowid, "refers_to": parent}
            for table, rowid, parent, _ in rows[:EXAMPLES]
        ],
    }


def wrong_versions(db):
    """Entities whose current version belongs to another id, or is missing."""
    found = []
    names = set(tables(db))
    for name in sorted(names):
        version = name + "_version"
        if version not in names:
            continue
        key = [column for column, _, primary in columns_of(db, name) if primary]
        if len(key) != 1:
            continue
        key = key[0]
        found.append(
            finding(
                db,
                f"current_version:{name}",
                f'SELECT t."{key}" AS id, t.current_version_id FROM "{name}" t'
                f' LEFT JOIN "{version}" v ON v.version_id=t.current_version_id'
                f' WHERE t.current_version_id IS NOT NULL AND (v.version_id IS NULL OR v."{key}" IS NOT t."{key}")',
                f"a {name} whose current version is missing or belongs to another {name}",
                kind="broken",
            )
        )
        found.append(
            finding(
                db,
                f"version_order:{name}",
                f'SELECT version_id, "{key}" AS id, observed_at, last_seen_at FROM "{version}"'
                " WHERE last_seen_at < observed_at",
                f"a {name} version last seen before it was first seen",
                kind="broken",
            )
        )
    return [item for item in found if item["count"]]


def never_filled(db):
    """Columns that no row of a table with enough rows has filled: a parser lost the field."""
    found = []
    for table in tables(db):
        if table == "queue" or table == "unmapped_field":
            continue
        rows = db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
        if rows < FILLED_MIN_ROWS:
            continue
        for column, _, primary in columns_of(db, table):
            if primary:
                continue
            filled = db.execute(
                f'SELECT 1 FROM "{table}" WHERE "{column}" IS NOT NULL LIMIT 1'
            ).fetchone()
            if filled is None:
                found.append({"table": table, "column": column, "rows": rows})
    return {
        "name": "never_filled",
        "kind": "gap",
        "meaning": "a column no row has a value in: the parser does not fill it (or the site"
        " stopped showing it)",
        "count": len(found),
        "examples": found,
    }


def unmapped(db):
    return finding(
        db,
        "unmapped_field",
        "SELECT entity, field, value_type, example FROM unmapped_field ORDER BY entity, field",
        "a field the pages have and no column takes: a column to add",
    )


def queue(db):
    """Pages given up, and pages failing now that will be tried again, by kind and error."""
    given_up = db.execute(
        "SELECT kind, status, substr(error,1,120) AS error, count(*) AS pages FROM queue"
        " WHERE status='failed' GROUP BY 1,2,3 ORDER BY pages DESC LIMIT ?",
        (QUEUE_LIMIT,),
    ).fetchall()
    retrying = db.execute(
        "SELECT kind, status, substr(error,1,120) AS error, count(*) AS pages FROM queue"
        " WHERE status='pending' AND error IS NOT NULL GROUP BY 1,2,3 ORDER BY pages DESC LIMIT ?",
        (QUEUE_LIMIT,),
    ).fetchall()
    names = ("kind", "status", "error", "pages")
    return [
        {
            "name": "queue_given_up",
            "kind": "gap",
            "meaning": "pages given up after every retry: an incident file has each one",
            "count": sum(row[3] for row in given_up),
            "examples": [dict(zip(names, row)) for row in given_up],
        },
        {
            "name": "queue_retrying",
            "kind": "gap",
            "meaning": "pages whose last attempt failed and that wait for a retry",
            "count": sum(row[3] for row in retrying),
            "examples": [dict(zip(names, row)) for row in retrying],
        },
    ]


def rule_violations(db, rules):
    """Rows already in the database that break a rule (written before the rule existed)."""
    found = []
    names = set(tables(db))
    for rule in rules:
        if rule.table not in names:
            continue
        item = finding(
            db,
            f"rule:{rule.table}.{rule.name}",
            f'SELECT rowid AS row, * FROM "{rule.table}" WHERE NOT ({rule.condition})',
            f"rows of {rule.table} that break the rule: {rule.condition}",
            kind="broken",
        )
        for example in item["examples"]:
            for column, value in list(example.items()):
                if isinstance(value, str) and len(value) > 120:
                    example[column] = value[:120] + "..."
        if item["count"]:
            found.append(item)
    return found


def report(database, rules=(), checks=(), *, quick=True, now=None):
    """Every finding about a database (read-only); a clean one has count 0 everywhere."""
    started = time.time()
    db = connect_read_only(database)
    try:
        findings = [sqlite_integrity(db, quick), foreign_keys(db)]
        findings += wrong_versions(db)
        findings += rule_violations(db, rules)
        findings.append(never_filled(db))
        findings.append(unmapped(db))
        findings += queue(db)
        for check in checks:
            try:
                findings.append(finding(db, check.name, check.query, check.meaning))
            except sqlite3.Error as error:
                findings.append(
                    {
                        "name": check.name,
                        "kind": "broken",  # a check that cannot run is a fault to fix
                        "meaning": check.meaning,
                        "count": None,
                        "error": f"{type(error).__name__}: {error}",
                        "examples": [],
                    }
                )
    finally:
        db.close()
    return {
        "database": str(database),
        "checked_at": time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now)
        ),
        "seconds": round(time.time() - started, 1),
        "broken": sum(1 for item in findings if item["kind"] == "broken" and item["count"] != 0),
        "gaps": sum(1 for item in findings if item["kind"] == "gap" and item["count"]),
        "findings": findings,
    }


def text(result):
    lines = [
        f"{result['database']}: broken {result['broken']}, gaps {result['gaps']}"
        f" (checked {result['checked_at']} in {result['seconds']} s)"
    ]
    for item in result["findings"]:
        if not item["count"] and not item.get("error"):
            continue
        count = item["count"] if item["count"] is not None else "error"
        lines.append(f"- [{item['kind']}] {item['name']}: {count} - {item['meaning']}")
        if item.get("error"):
            lines.append(f"    {item['error']}")
        for example in item["examples"]:
            lines.append("    " + json.dumps(example, ensure_ascii=False, default=str))
    return "\n".join(lines)


def platform(name):
    """(database, rules, checks) of a platform by name."""
    from . import paths

    if name == "fiverr":
        from .fiverr.db import rules as module

        return paths.FIVERR_DB, module.RULES, module.CHECKS
    if name == "upwork":
        from .upwork.db import rules as module

        return paths.UPWORK_DB, module.RULES, module.CHECKS
    if name == "freelancehunt":
        from .freelancehunt.db import rules as module

        return paths.FREELANCEHUNT_DB, module.RULES, module.CHECKS
    raise ValueError(f"unknown platform: {name}")


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--platform", required=True, choices=("fiverr", "upwork", "freelancehunt"))
    cli.add_argument("--db", type=Path, help="another copy of the platform's database")
    cli.add_argument("--full", action="store_true", help="PRAGMA integrity_check, not quick")
    cli.add_argument("--json", action="store_true")
    args = cli.parse_args(argv)
    database, rules, checks = platform(args.platform)
    result = report(args.db or database, rules, checks, quick=not args.full)
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else text(result))
    return 1 if result["broken"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
