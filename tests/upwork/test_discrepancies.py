import sqlite3
from pathlib import Path
import tempfile
import unittest

from fl_curiosity import results
from fl_curiosity.upwork.db import core
from fl_curiosity.results import Seen
from fl_curiosity.upwork.discrepancies import discrepancies, render_html

PAGE = {"availability": "available", "url": "https://www.upwork.com/jobs/~1"}


class DiscrepancyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.database = Path(self.tmp.name) / "upwork.sqlite"
        core.prepare(self.database)
        self.save(
            Seen("job_card", "~1", {"contract_type": "fixed", "budget_cents": 5000}),
            Seen("job", "~1", PAGE | {"contract_type": "fixed", "budget_cents": 15000}),
            Seen("job_card", "~2", {"contract_type": "hourly", "hourly_min_cents": 1000}),
            Seen("job", "~2", PAGE | {"contract_type": "hourly", "hourly_min_cents": 1000}),
            Seen("job_card", "~3", {"contract_type": "fixed", "budget_cents": 100}),
        )
        self.addCleanup(self.tmp.cleanup)

    def save(self, *items):
        with results.transaction(self.database) as db:
            results.write(db, items, "2026-12-07T00:00:00+00:00")

    def open_readonly(self):
        return sqlite3.connect(self.database.resolve().as_uri() + "?mode=ro", uri=True)

    def test_discrepancies_only_where_card_and_page_differ(self):
        db = self.open_readonly()
        try:
            rows = discrepancies(db)
        finally:
            db.close()
        self.assertEqual([row["job_id"] for row in rows], ["~1"])
        self.assertEqual(rows[0]["differences"]["budget_cents"], (5000, 15000))

    def test_current_page_wins(self):
        self.save(Seen("job", "~1", PAGE | {"contract_type": "fixed", "budget_cents": 5000}))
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
                "card": {"budget_cents": "<b>50</b>"},
                "page": {"budget_cents": "<b>150</b>"},
                "differences": {"budget_cents": ("<b>50</b>", "<b>150</b>")},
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
