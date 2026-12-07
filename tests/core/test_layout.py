"""Native launcher and offline state migration regression proofs."""

from contextlib import closing
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from fl_curiosity.tests.paths import REPO_ROOT, STATE_TESTS
from fl_curiosity import migrate_paths

ROOT = REPO_ROOT


class LayoutTests(unittest.TestCase):
    def setUp(self):
        directory = STATE_TESTS
        directory.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=directory)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.old = self.root / "parsing"
        self.new = self.root / "fl-curiosity"

    def test_single_package_has_no_old_import_or_filesystem_entry(self):
        import fl_curiosity

        self.assertEqual(ROOT, Path(fl_curiosity.__file__).resolve().parent)
        self.assertIsNone(importlib.util.find_spec("parsing"))
        self.assertFalse((ROOT.parent / "parsing").exists())
        self.assertFalse((ROOT.parent / "parsing.py").exists())

    def test_native_cli_and_module_work_from_another_directory(self):
        for arguments in (["--help"], ["--module", "fl_curiosity.upwork.collect", "--help"]):
            result = subprocess.run(
                [sys.executable, "-X", "utf8", "-B", str(ROOT / "run.py"), *arguments],
                cwd=self.root,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn("usage:", result.stdout)

    def test_old_module_argument_is_rejected(self):
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "run.py"), "--module", "parsing.test_core"],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn("requires a fl_curiosity module", result.stderr)

    def test_metadata_changes_only_local_path_fields(self):
        old = str(self.old / "state/raw.json")
        value = {
            "raw_file": old,
            "url": old,
            "command": old,
            "raw_json": old,
            "source_record": {"path": old},
            "evidence": {"path": old},
            "id": "parsing/unchanged",
        }
        actual = migrate_paths.metadata(value, self.old, self.new)
        self.assertEqual(str(self.new / "state/raw.json"), actual["raw_file"])
        self.assertEqual(str(self.new / "state/raw.json"), actual["evidence"]["path"])
        for key in ("url", "command", "raw_json", "source_record", "id"):
            self.assertEqual(value[key], actual[key])
        self.assertEqual(
            str(self.root / "parsing-other/a"),
            migrate_paths.rebase(str(self.root / "parsing-other/a"), self.old, self.new),
        )

    def test_database_preserves_native_cells_ids_and_append_only_triggers(self):
        database = self.root / "observations.sqlite"
        backup = self.root / "proof/observations.sqlite"
        raw = json.dumps({"path": str(self.old / "raw.json")})
        trigger = "CREATE TRIGGER immutable_sources_update BEFORE UPDATE ON sources BEGIN SELECT RAISE(ABORT,'immutable'); END"
        with closing(sqlite3.connect(database)) as db, db:
            db.execute(
                "CREATE TABLE sources(id TEXT PRIMARY KEY,locator TEXT,source_key TEXT,raw_json TEXT)"
            )
            db.execute(
                "INSERT INTO sources VALUES(?,?,?,?)",
                ("same-id", str(self.old / "raw.json"), "same-source", raw),
            )
            db.execute(trigger)
        self.assertEqual(1, migrate_paths.database(database, backup, self.old, self.new))
        with closing(sqlite3.connect(database)) as db:
            row = db.execute("SELECT * FROM sources").fetchone()
            self.assertEqual(("same-id", str(self.new / "raw.json"), "same-source", raw), row)
            self.assertEqual(
                trigger,
                db.execute("SELECT sql FROM sqlite_master WHERE type='trigger'").fetchone()[0],
            )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE sources SET locator='bad'")
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(
                str(self.old / "raw.json"), db.execute("SELECT locator FROM sources").fetchone()[0]
            )
        self.assertEqual(0, migrate_paths.database(database, backup, self.old, self.new))

    def test_json_backup_and_second_run_preserve_native_bytes(self):
        self.new.mkdir()
        state = self.new / "state"
        state.mkdir()
        raw = b"server bytes, unchanged"
        (state / "raw.html").write_bytes(raw)
        path = state / "receipt.json"
        before = json.dumps(
            {
                "raw_file": str(self.old / "state/raw.html"),
                "raw_json": {"path": str(self.old / "server")},
            }
        ).encode()
        path.write_bytes(before)
        proof = state / "proof"
        first = migrate_paths.migrate(self.new, proof)
        self.assertEqual(1, len(first["json_files"]))
        self.assertEqual(before, (proof / "before/state/receipt.json").read_bytes())
        self.assertEqual(raw, (state / "raw.html").read_bytes())
        self.assertEqual([], migrate_paths.migrate(self.new, proof)["json_files"])
        self.assertFalse(self.old.exists())


if __name__ == "__main__":
    unittest.main()
