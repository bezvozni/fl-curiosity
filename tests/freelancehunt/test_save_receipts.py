"""Crash recovery must not append the same acquisition twice to entity tables."""

from copy import deepcopy
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from fl_curiosity.freelancehunt.legacy.save_employer import save_employer
from fl_curiosity.freelancehunt.legacy.save_files import prepare_database, save_showcase
from fl_curiosity.freelancehunt.legacy.save_freelancer import save_freelancer
from fl_curiosity.freelancehunt.legacy.save_project import save_project
from fl_curiosity.freelancehunt.parsing.project import parse_project
from fl_curiosity.tests.paths import FREELANCEHUNT_FIXTURES


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Path(self.temporary.name) / "entities.sqlite"
        self.database.touch()
        prepare_database(self.database)

    def test_unchanged_schema_restart_skips_full_foreign_key_scan(self):
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("CREATE TABLE fk_parent(id INTEGER PRIMARY KEY)")
            db.execute("CREATE TABLE fk_child(parent INTEGER REFERENCES fk_parent(id))")
            db.execute("INSERT INTO fk_child VALUES(42)")
            db.commit()
        # No migration happens: the restart does not rescan every row.
        prepare_database(self.database)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("DROP INDEX bids_bid_id_history")
            db.commit()
        # A real schema change still validates the whole database.
        with self.assertRaisesRegex(ValueError, "Foreign key check failed"):
            prepare_database(self.database)

    def count(self):
        with closing(sqlite3.connect(self.database)) as db:
            return db.execute("SELECT count(*) FROM records").fetchone()[0]

    def cases(self):
        raw = json.loads(
            (FREELANCEHUNT_FIXTURES / "data/project-category-raw.json").read_text(encoding="utf-8")
        )
        project = parse_project(raw)
        employer = {
            "url": "https://freelancehunt.com/employer/test.html",
            "name": "Test",
            "observed_at": "2026-11-24T00:00:00Z",
        }
        freelancer = {
            **employer,
            "url": "https://freelancehunt.com/freelancer/test.html",
            "portfolio": {"items": []},
        }
        showcase = {
            "kind": "showcase",
            "source_url": "https://freelancehunt.com/showcase/work/test/123.html",
            "source_id": 123,
            "title": "Test",
            "observed_at": employer["observed_at"],
            "complete": False,
            "access": "public",
            "native_json": [],
            "downloads": [],
            "files": [],
        }
        return (
            (save_project, [project]),
            (save_employer, employer),
            (save_freelancer, freelancer),
            (save_showcase, showcase),
        )

    def test_each_native_saver_commits_receipt_with_data_and_preserves_normal_append(self):
        for index, (save, data) in enumerate(self.cases()):
            with self.subTest(saver=save.__name__):
                first = save(data, database=self.database, acquisition_id=f"task:{index}")
                count = self.count()
                self.assertEqual(
                    save(data, database=self.database, acquisition_id=f"task:{index}"), first
                )
                self.assertEqual(self.count(), count)
                save(data, database=self.database)
                self.assertGreater(self.count(), count)

    def test_receipt_rejects_changed_payload_without_new_rows(self):
        for index, (save, data) in enumerate(self.cases()):
            save(data, database=self.database, acquisition_id=f"task:{index}")
            count = self.count()
            changed = deepcopy(data)
            (changed[0] if isinstance(changed, list) else changed)["observed_at"] = "changed"
            with self.assertRaisesRegex(ValueError, "acquisition_payload_mismatch"):
                save(changed, database=self.database, acquisition_id=f"task:{index}")
            self.assertEqual(self.count(), count)

    def test_failed_native_transaction_has_no_receipt_or_partial_project(self):
        save, projects = self.cases()[0]
        broken = deepcopy(projects)
        broken.append({**projects[0], "project_id": -1})
        with self.assertRaises(ValueError):
            save(broken, database=self.database, acquisition_id="failed")
        self.assertEqual(self.count(), 0)
        save(projects, database=self.database, acquisition_id="failed")
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
