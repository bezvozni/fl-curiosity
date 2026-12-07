import sqlite3
from pathlib import Path
import tempfile
import unittest

from fl_curiosity import results
from fl_curiosity.upwork.db import core
from fl_curiosity.upwork.discrepancies import discrepancies, render_html


class DiscrepancyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.database = Path(self.tmp.name) / "upwork.sqlite"
        core.prepare(self.database)
        with core.transaction(self.database) as db:
            results.seen(db, "job_card", "~1", {"contract_model": "fixed", "budget": 50}, "t1")
            results.seen(db, "job", "~1", {"contract_model": "fixed", "budget": 150}, "t2")
            results.seen(
                db,
                "job_card",
                "~2",
                {"contract_model": "hourly", "hourly_min": 10, "hourly_max": 20},
                "t3",
            )
            results.seen(
                db,
                "job",
                "~2",
                {"contract_model": "hourly", "hourly_min": 10, "hourly_max": 20},
                "t4",
            )
            results.seen(db, "job_card", "~3", {"contract_model": "fixed", "budget": 1}, "t5")
        self.addCleanup(self.tmp.cleanup)

    def open_readonly(self):
        return sqlite3.connect(self.database.resolve().as_uri() + "?mode=ro", uri=True)

    def test_discrepancies_only_where_card_and_page_differ(self):
        db = self.open_readonly()
        try:
            rows = discrepancies(db)
        finally:
            db.close()
        self.assertEqual([row["job_id"] for row in rows], ["~1"])
        self.assertEqual(rows[0]["differences"]["budget"], (50, 150))

    def test_latest_snapshot_wins(self):
        with core.transaction(self.database) as db:
            results.seen(db, "job_card", "~1", {"contract_model": "fixed", "budget": 150}, "t6")
        db = self.open_readonly()
        try:
            rows = discrepancies(db)
        finally:
            db.close()
        self.assertEqual(rows, [])

    def test_card_only_job_is_ignored(self):
        db = self.open_readonly()
        try:
            job_ids = {row["job_id"] for row in discrepancies(db)}
        finally:
            db.close()
        self.assertNotIn("~3", job_ids)

    def test_render_html_escapes_database_text(self):
        rows = [
            {
                "job_id": "<script>~1</script>",
                "card": {"budget": "<b>50</b>"},
                "page": {"budget": "<b>150</b>"},
                "differences": {"budget": ("<b>50</b>", "<b>150</b>")},
            }
        ]
        output = render_html(rows)
        self.assertNotIn("<script>", output)
        self.assertIn("&lt;script&gt;", output)
        self.assertNotIn("<b>50</b>", output)
        self.assertIn("&lt;b&gt;50&lt;/b&gt;", output)

    def test_render_html_empty(self):
        self.assertIn("No discrepancies.", render_html([]))


if __name__ == "__main__":
    unittest.main()
