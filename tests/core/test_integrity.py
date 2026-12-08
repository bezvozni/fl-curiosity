"""Data checks: rules reject a row that cannot be right; the report finds what is broken or missing."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from fl_curiosity import report, storage
from fl_curiosity.collection import collector
from fl_curiosity.storage import integrity
from fl_curiosity.storage.integrity import Check, Rule
from fl_curiosity.storage import Seen, transaction
from tests.upwork.test_database import JOB, SEARCH, FakeUpwork, job_body, search_body
from fl_curiosity.upwork import collect
from fl_curiosity.upwork.db import rules as upwork_rules
from fl_curiosity.upwork.db.core import prepare as prepare_upwork

SCHEMA = """
CREATE TABLE IF NOT EXISTS item (
    item_id INTEGER PRIMARY KEY,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES item_version(version_id)
);
CREATE TABLE IF NOT EXISTS item_version (
    version_id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES item(item_id),
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    title TEXT,
    rating REAL,
    lost TEXT
);
"""
RULES = (
    Rule("item_version", "title", "title IS NOT NULL"),
    Rule("item_version", "rating", "rating BETWEEN 0 AND 5"),
)
AT = "2026-12-08T00:00:00+00:00"


class RuleTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.database = self.folder / "items.sqlite"
        storage.prepare(self.database, SCHEMA, RULES)

    def save(self, *items):
        with transaction(self.database) as db:
            return storage.write(db, items, AT)

    def rows(self, query):
        db = sqlite3.connect(self.database)
        try:
            return db.execute(query).fetchall()
        finally:
            db.close()

    def test_a_row_breaking_a_rule_rolls_back_its_whole_page(self):
        self.save(Seen("item", 1, {"title": "One", "rating": 4.5}))
        with self.assertRaisesRegex(sqlite3.IntegrityError, r"rule item_version\.rating"):
            self.save(
                Seen("item", 2, {"title": "Two", "rating": 4}),
                Seen("item", 3, {"title": "Three", "rating": 7}),
            )
        with self.assertRaisesRegex(sqlite3.IntegrityError, r"rule item_version\.title"):
            self.save(Seen("item", 4, {"title": None}))
        # A rule reads like CHECK: NULL passes; nothing of the rejected pages was kept.
        self.save(Seen("item", 5, {"title": "Five", "rating": None}))
        self.assertEqual([(1,), (5,)], self.rows("SELECT item_id FROM item ORDER BY item_id"))

    def test_a_start_replaces_the_rules_without_a_new_layout(self):
        storage.prepare(self.database, SCHEMA, RULES[:1])
        self.save(Seen("item", 1, {"title": "One", "rating": 9}))
        names = {
            name for (name,) in self.rows("SELECT name FROM sqlite_master WHERE type='trigger'")
        }
        self.assertEqual(
            {"rule_item_version_title_insert", "rule_item_version_title_update"}, names
        )
        # The row written while the rule was off is what the report shows.
        storage.prepare(self.database, SCHEMA, RULES)
        found = by_name(integrity.report(self.database, RULES))
        self.assertEqual(1, found["rule:item_version.rating"]["count"])
        self.assertEqual("broken", found["rule:item_version.rating"]["kind"])

    def test_the_report_finds_lost_columns_wrong_versions_and_failing_checks(self):
        for number in range(integrity.FILLED_MIN_ROWS):
            self.save(Seen("item", number + 1, {"title": f"Item {number}", "rating": 5}))
        db = sqlite3.connect(self.database)
        db.execute("UPDATE item SET current_version_id=1 WHERE item_id=2")
        db.execute("INSERT INTO unmapped_field VALUES('item','item.color','text','red')")
        db.commit()
        db.close()
        checks = (
            Check("unrated", "SELECT item_id FROM item_version WHERE rating < 5", "below five"),
            Check("bad", "SELECT nothing FROM item", "a query that cannot run"),
        )
        result = integrity.report(self.database, RULES, checks)
        found = by_name(result)
        self.assertEqual(0, found["sqlite_integrity"]["count"])
        self.assertEqual(0, found["foreign_keys"]["count"])
        self.assertEqual(
            [{"id": 2, "current_version_id": 1}], found["current_version:item"]["examples"]
        )
        lost = found["never_filled"]["examples"]
        self.assertEqual([{"table": "item_version", "column": "lost", "rows": 100}], lost)
        self.assertEqual("item.color", found["unmapped_field"]["examples"][0]["field"])
        self.assertEqual(0, found["unrated"]["count"])
        self.assertIsNone(found["bad"]["count"])
        self.assertEqual(2, result["broken"])  # the wrong version and the check that failed
        self.assertIn("never_filled", integrity.text(result))


def by_name(result):
    return {item["name"]: item for item in result["findings"]}


class PlatformRuleTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.database = self.folder / "upwork.sqlite"

    def test_a_page_a_rule_rejects_is_an_incident_and_collection_goes_on(self):
        undated = job_body(posted=None)  # an open job always says when it was posted
        pages = {
            SEARCH: search_body(["~01", "~02"]),
            JOB: undated,
            "https://www.upwork.com/jobs/~02": job_body(identity="~02"),
        }
        site = FakeUpwork(pages)
        run = collector.Collector(
            collect.site(page=site.get), self.database, self.folder / "state", workers=1
        )
        run.run(until_idle=True)
        db = sqlite3.connect(self.database)
        try:
            queue = dict(db.execute("SELECT url, status || ' ' || coalesce(error,'') FROM queue"))
            versions = db.execute("SELECT job_id FROM job_version").fetchall()
        finally:
            db.close()
        self.assertTrue(queue[JOB].startswith("pending IntegrityError: rule job_version.posted_at"))
        self.assertEqual("done ", queue["https://www.upwork.com/jobs/~02"])
        self.assertEqual([("~02",)], versions)
        incidents = list((self.folder / "state" / "incidents").glob("*.json"))
        record = json.loads(incidents[0].read_text(encoding="utf-8"))
        self.assertIn("rule job_version.posted_at", record["error"])
        self.assertTrue(record["body_file"])

    def test_platform_rules_and_checks_run_on_their_databases(self):
        prepare_upwork(self.database)
        result = integrity.report(self.database, upwork_rules.RULES, upwork_rules.CHECKS)
        self.assertEqual(0, result["broken"], integrity.text(result))
        for name in ("fiverr", "freelancehunt"):
            database, rules, checks = integrity.platform(name)
            path = self.folder / database.name
            module = __import__(f"fl_curiosity.{name}.db.core", fromlist=["prepare"])
            module.prepare(path)
            result = integrity.report(path, rules, checks)
            self.assertEqual(0, result["broken"], integrity.text(result))

    def test_the_morning_report_shows_what_the_collector_found(self):
        state = self.folder / "state"
        state.mkdir()
        prepare_upwork(self.database)
        found = integrity.report(self.database, upwork_rules.RULES, upwork_rules.CHECKS)
        found["findings"].append({"name": "foreign_keys", "kind": "broken", "count": 3})
        found["findings"].append({"name": "job_page_not_read", "kind": "gap", "count": 4})
        (state / collector.INTEGRITY).write_text(json.dumps(found), encoding="utf-8")
        platforms = {
            "upwork": dict(report.PLATFORMS["upwork"], state=state, database=self.database)
        }
        section = report.build(12, platforms)["platforms"]["upwork"]
        self.assertEqual({"foreign_keys": 3}, section["collector"]["data_broken"])
        self.assertEqual({"job_page_not_read": 4}, section["collector"]["data_gaps"])
        self.assertTrue(any("foreign_keys 3" in line for line in section["problems"]))


if __name__ == "__main__":
    unittest.main()
