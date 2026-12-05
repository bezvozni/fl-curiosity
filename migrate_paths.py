"""One-time, offline rebasing of owned local metadata after the directory rename.

Raw bodies, native JSON strings, IDs and historical command lines are preserved.
Run only while producers are stopped. No runtime fallback uses this module.
"""

from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

PATH_KEYS = {
    "local_path",
    "database",
    "parsed_file",
    "manifest",
    "stop_file",
    "target",
    "raw_file",
    "raw_json_path",
    "raw_json_file",
    "parsed_json_file",
    "receipt_file",
    "path",
    "report_path",
    "file",
    "run_directory",
    "stdout_log",
    "stderr_log",
    "source_file",
    "input_cards",
    "cards_file",
    "directory",
    "file_path",
}
NATIVE_KEYS = {"raw", "raw_json", "body", "html", "text", "native", "source_record"}
PATH_COLUMNS = {
    ("sources", "locator"),
    ("download_events", "local_path"),
    ("portfolio_download_events", "local_path"),
}
JSON_COLUMNS = {"config_json", "context_json", "request_json", "status_json", "payload"}


def rebase(value, old, new):
    if not isinstance(value, str):
        return value
    normalized = value.replace("\\", "/")
    prefix = str(old).replace("\\", "/").rstrip("/")
    if normalized.lower() == prefix.lower():
        return str(new)
    if normalized.lower().startswith(prefix.lower() + "/"):
        return str(new / Path(normalized[len(prefix) + 1 :]))
    if normalized.startswith("parsing/"):
        return "fl-curiosity/" + normalized[len("parsing/") :]
    return value


def metadata(value, old, new):
    if isinstance(value, list):
        return [metadata(item, old, new) for item in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if key in NATIVE_KEYS:
            result[key] = item
        elif key in PATH_KEYS and isinstance(item, str):
            result[key] = rebase(item, old, new)
        else:
            result[key] = metadata(item, old, new)
    return result


def cell(table, column, value, old, new):
    if (table, column) in PATH_COLUMNS:
        return rebase(value, old, new)
    if column in JSON_COLUMNS and isinstance(value, str):
        try:
            decoded = json.loads(value)
        except ValueError:
            return value
        updated = metadata(decoded, old, new)
        if updated != decoded:
            return json.dumps(updated, ensure_ascii=False)
    return value


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def database(path, backup, old, new):
    """Prove every cell equals its explicitly transformed preimage; retain triggers."""
    with closing(sqlite3.connect(path)) as db:
        tables = [
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        changes = []
        expected = hashlib.sha256()
        for table in sorted(tables):
            columns = [row[1] for row in db.execute("PRAGMA table_info(" + quote(table) + ")")]
            for row in db.execute("SELECT rowid,* FROM " + quote(table) + " ORDER BY rowid"):
                transformed = tuple(
                    cell(table, key, value, old, new) for key, value in zip(columns, row[1:])
                )
                expected.update(repr((table, row[0], transformed)).encode())
                for key, before, after in zip(columns, row[1:], transformed):
                    if before != after:
                        changes.append((table, key, row[0], after))
        if not changes:
            return 0
        backup.parent.mkdir(parents=True, exist_ok=True)
        if backup.exists():
            raise FileExistsError(backup)
        with closing(sqlite3.connect(backup)) as copy:
            db.backup(copy)
        triggers = list(
            db.execute("SELECT name,sql FROM sqlite_master WHERE type='trigger' ORDER BY name")
        )
        with db:
            db.execute("BEGIN IMMEDIATE")
            affected = {table for table, _, _, _ in changes}
            removed = [
                (name, sql)
                for name, sql in triggers
                if name in {"immutable_" + table + "_update" for table in affected}
            ]
            for name, _ in removed:
                db.execute("DROP TRIGGER " + quote(name))
            for table, key, rowid, value in changes:
                db.execute(
                    "UPDATE " + quote(table) + " SET " + quote(key) + "=? WHERE rowid=?",
                    (value, rowid),
                )
            for _, sql in removed:
                db.execute(sql)
            actual = hashlib.sha256()
            for table in sorted(tables):
                for row in db.execute("SELECT rowid,* FROM " + quote(table) + " ORDER BY rowid"):
                    actual.update(repr((table, row[0], tuple(row[1:]))).encode())
            assert actual.digest() == expected.digest(), "Unexpected database cell change"
            assert (
                list(
                    db.execute(
                        "SELECT name,sql FROM sqlite_master WHERE type='trigger' ORDER BY name"
                    )
                )
                == triggers
            ), "Triggers changed"
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert not list(db.execute("PRAGMA foreign_key_check"))
        return len(changes)


def migrate(root, proof):
    root, proof = root.resolve(), proof.resolve()
    old = root.parent / "parsing"
    report = {"json_files": [], "database_cells": {}, "native_files": 0}
    excluded = {"dev-tools", "tests", "catalogue-tests", proof.name}
    for path in sorted(root.rglob("*")):
        if not path.is_file() or "state" not in path.relative_to(root).parts:
            continue
        if any(part in excluded for part in path.relative_to(root).parts):
            continue
        relative = path.relative_to(root)
        backup = proof / "before" / relative
        if path.suffix in {".sqlite", ".db"}:
            count = database(path, backup, old, root)
            if count:
                report["database_cells"][str(relative)] = count
        elif path.suffix == ".json":
            body = path.read_bytes()
            try:
                before = json.loads(body.decode("utf-8-sig"))
            except (UnicodeError, ValueError):
                continue
            after = metadata(before, old, root)
            if before == after:
                continue
            backup.parent.mkdir(parents=True, exist_ok=True)
            with backup.open("xb") as stream:
                stream.write(body)
            path.write_text(
                json.dumps(after, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            assert json.loads(path.read_text(encoding="utf-8")) == after
            report["json_files"].append(str(relative))
    return report


if __name__ == "__main__":
    root = Path(__file__).resolve().parent
    proof = root / "state/rename-proof-20261123"
    if (proof / "metadata.json").exists():
        raise SystemExit("Migration already recorded; inspect its proof instead of overwriting it")
    report = migrate(root, proof)
    (proof / "metadata.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "json_files": len(report["json_files"]),
                "databases": len(report["database_cells"]),
                "cells": sum(report["database_cells"].values()),
            }
        )
    )
