"""Project page text -> parsed project with bids -> v2 database rows. No network."""

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import socket
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fl_curiosity.freelancehunt.db.core import prepare
from fl_curiosity.freelancehunt.kinds.project import save_project
from fl_curiosity.freelancehunt.kinds.project import parse_project, parse_project_text
from fl_curiosity.tests.paths import FREELANCEHUNT_FIXTURES, STATE_TESTS


class ProjectParsingTests(unittest.TestCase):
    def setUp(self):
        fixture = FREELANCEHUNT_FIXTURES / "data/project-category-raw.json"
        self.raw = json.loads(fixture.read_text(encoding="utf-8"))

    def parse_text(self, html=None):
        return parse_project_text(
            html or self.raw["html"],
            self.raw["url"],
            observed_at=self.raw["fetched_at"],
            responses=self.raw.get("responses", ()),
            load=self.raw.get("load"),
        )

    def fresh_database(self, folder):
        database = Path(folder) / "project.sqlite"
        prepare(database)
        return database

    def test_text_and_raw_shot_give_the_same_project(self):
        self.assertEqual(self.parse_text(), parse_project(self.raw))

    def test_saved_text_becomes_project_and_nine_bids_without_network(self):
        before = deepcopy(self.raw)
        STATE_TESTS.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=STATE_TESTS) as folder:
            database = self.fresh_database(folder)
            with patch.object(socket, "socket", side_effect=AssertionError("Unexpected network")):
                project = dict(self.parse_text(), category_ids=[192])
                counts = save_project([project], database)
            self.assertEqual(counts["projects"], 1)
            self.assertEqual(counts["bids"], 9)
            with closing(sqlite3.connect(database)) as db:
                self.assertEqual(
                    db.execute("SELECT project_id FROM projects").fetchall(), [(1657908,)]
                )
                self.assertEqual(
                    {row[0] for row in db.execute("SELECT bid_id FROM bids")},
                    {bid["bid_id"] for bid in project["bids"]["items"]},
                )
        self.assertEqual(self.raw, before)

    def test_changing_one_selector_changes_only_that_field(self):
        before = self.parse_text()
        html = self.raw["html"] + '<div class="manual-budget">Example budget</div>'
        target = "fl_curiosity.freelancehunt.kinds.project.PROJECT_BUDGET"
        with patch(target, ".manual-budget"):
            after = self.parse_text(html)
        self.assertEqual(after["budget"], "Example budget")
        self.assertEqual(after["project_id"], before["project_id"])
        self.assertEqual(after["bids"], before["bids"])

    def test_reparse_without_fetch_time_keeps_it_unknown_and_save_refuses(self):
        project = parse_project_text(self.raw["html"], self.raw["url"])
        self.assertIsNone(project["observed_at"])
        STATE_TESTS.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=STATE_TESTS) as folder:
            database = self.fresh_database(folder)
            with self.assertRaisesRegex(ValueError, "observed_at is unknown"):
                save_project([project], database)

    def test_quotes_in_title_are_stored_as_text(self):
        project = self.parse_text()
        project["title"] = "'); DROP TABLE bids; --"
        STATE_TESTS.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=STATE_TESTS) as folder:
            database = self.fresh_database(folder)
            save_project([project], database)
            with closing(sqlite3.connect(database)) as db:
                self.assertEqual(
                    db.execute("SELECT title FROM projects").fetchone(), (project["title"],)
                )
                self.assertEqual(db.execute("SELECT count(*) FROM bids").fetchone(), (9,))


if __name__ == "__main__":
    unittest.main()
