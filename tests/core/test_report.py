"""Morning report: growth, freshness, collector problems and CAPTCHA cost, read-only."""

import json
from pathlib import Path
import tempfile
import time
import unittest

from fl_curiosity import captcha_ledger, report
from fl_curiosity.tests.upwork.test_v2 import JOB, SEARCH, job_body, search_body
from fl_curiosity.upwork.db.core import prepare, transaction
from fl_curiosity.upwork.kinds import kind_of

NOW = 1764932400.0  # 2025-12-05T11:00:00Z


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.upwork = self.folder / "upwork-state"
        self.fiverr = self.folder / "fiverr-state"
        self.upwork.mkdir()
        self.fiverr.mkdir()
        self.database = self.folder / "upwork-v2.sqlite"
        prepare(self.database)
        self.platforms = {
            "upwork": dict(report.PLATFORMS["upwork"], state=self.upwork, database=self.database),
            "fiverr": dict(
                report.PLATFORMS["fiverr"],
                state=self.fiverr,
                database=self.folder / "absent.sqlite",
            ),
        }

    def save(self, url, body, at, task=None):
        kind = kind_of(url, task)
        with transaction(self.database) as db:
            kind.save(db, kind.parse(body, url), at)

    def test_night_growth_freshness_problems_and_captcha_cost(self):
        published = "2025-12-05T10:00:00Z"
        body = search_body(["~01", "~02"]).replace(b"2026-12-05T10:00:00Z", published.encode())
        self.save(SEARCH, body, "2025-12-05T10:02:00+00:00")
        page = job_body().replace(b"2026-12-05T10:00:00Z", published.encode())
        self.save(JOB, page, "2025-12-05T10:05:00+00:00", "detail")
        (self.upwork / "result.json").write_text(
            json.dumps({"fatal": False, "head_age_seconds": 20, "results_errors": 0})
        )
        captcha_ledger.record(self.upwork, 3, now=NOW)
        (self.fiverr / "status.json").write_text(json.dumps({"tasks": {"failed": 2}}))
        built = report.build(12, 2.0, self.platforms, now=NOW)
        upwork = built["platforms"]["upwork"]
        self.assertEqual(upwork["growth"]["jobs"], 2)
        self.assertEqual(upwork["growth"]["job_snapshots"], 1)
        self.assertEqual(upwork["coverage"]["new_jobs"], 2)
        self.assertEqual(upwork["coverage"]["with_job_page"], 1)
        self.assertEqual(upwork["coverage"]["minutes_publish_to_found_median"], 2.0)
        self.assertEqual(upwork["coverage"]["minutes_found_to_page_median"], 3.0)
        self.assertEqual(upwork["captcha"]["solves"], 3)
        self.assertEqual(upwork["captcha"]["estimated_usd"], 0.006)
        self.assertIn(
            "1 новых заказов пока без страницы заказа (без закрытых и приватных)",
            upwork["problems"],
        )
        self.assertEqual(upwork["coverage"]["published_earlier"], 0)
        fiverr = built["platforms"]["fiverr"]
        self.assertIn("2 страниц удалены на сайте (404/410)", fiverr["problems"])
        self.assertIn("базы результатов ещё нет", fiverr["problems"])
        self.assertFalse(fiverr["captcha"]["counted"])
        text = report.text(built)
        self.assertIn("Upwork:", text)
        self.assertIn("решения этой площадки ещё не считаются", text)

    def test_backfilled_old_jobs_do_not_count_as_slow_detection(self):
        old = "2025-11-05T10:00:00Z"
        body = search_body(["~01"]).replace(b"2026-12-05T10:00:00Z", old.encode())
        self.save(SEARCH, body, "2025-12-05T10:02:00+00:00")
        cover = report.build(12, 2.0, self.platforms, now=NOW)["platforms"]["upwork"]["coverage"]
        self.assertEqual(cover["new_jobs"], 1)
        self.assertEqual(cover["published_earlier"], 1)
        self.assertIsNone(cover["minutes_publish_to_found_median"])

    def test_old_rows_are_not_counted_as_growth(self):
        self.save(SEARCH, search_body(["~01"]), "2025-12-01T10:00:00+00:00")
        built = report.build(12, 2.0, self.platforms, now=NOW)
        self.assertEqual(built["platforms"]["upwork"]["growth"]["jobs"], 0)
        self.assertIn("за период ничего не добавилось", built["platforms"]["upwork"]["problems"])

    def test_upwork_transport_counts_solves_in_its_state_folder(self):
        import threading
        from unittest.mock import patch

        from fl_curiosity.transport import HubTransport
        from fl_curiosity.upwork.polite import PoliteTransport, RateGate

        gate = RateGate(threading.Event(), path=self.upwork / "rates.json")
        transport = PoliteTransport(("www.upwork.com",), gate=gate)

        def solved(*args, **options):
            transport.solves += 2
            return b"page", 200, args[0]

        with patch.object(HubTransport, "get", side_effect=solved):
            transport.get("https://www.upwork.com/jobs/~01")
        self.assertEqual(sum(captcha_ledger.read(self.upwork).values()), 2)


if __name__ == "__main__":
    unittest.main()
