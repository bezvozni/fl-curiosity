"""Every X_version of every platform has a (key, observed_at) index (telemetry, 2026-12-07)."""

import importlib
from pathlib import Path
import sqlite3
import tempfile
import unittest

from fl_curiosity import results
from fl_curiosity.tests.paths import REPO_ROOT

PLATFORMS = ("fiverr", "upwork", "freelancehunt")


class VersionIndexes(unittest.TestCase):
    def setUp(self):
        folder = REPO_ROOT / "data" / "tmp" / "tests"
        folder.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=folder)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def check(self, database):
        db = sqlite3.connect(database)
        try:
            schema = results.Schema(db)
            versions = 0
            for name, table in schema.tables.items():
                if name + "_version" not in schema.tables or not schema.is_entity(name):
                    continue
                versions += 1
                for columns in ((table.key[0], "observed_at"), ("observed_at",)):
                    self.assertTrue(
                        results.has_index(db, name + "_version", columns),
                        f"{name}_version has no index on {columns}",
                    )
            self.assertGreater(versions, 0)
            self.assertEqual(results.LAYOUT, db.execute("PRAGMA user_version").fetchone()[0])
        finally:
            db.close()

    def test_every_version_table_has_key_and_time_indexes(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                core = importlib.import_module(f"fl_curiosity.{platform}.db.core")
                database = self.root / f"{platform}.sqlite"
                core.prepare(database)
                self.check(database)

    def test_an_older_layout_is_refused(self):
        # Layout 8 changed tables (issues #141, #145): an older database starts again empty.
        core = importlib.import_module("fl_curiosity.freelancehunt.db.core")
        database = self.root / "freelancehunt.sqlite"
        core.prepare(database)
        db = sqlite3.connect(database)
        db.execute("PRAGMA user_version=7")
        db.commit()
        db.close()
        with self.assertRaisesRegex(ValueError, "not a layout 8 result database"):
            core.prepare(database)


if __name__ == "__main__":
    unittest.main()
