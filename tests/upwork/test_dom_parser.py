import json
import hashlib
import gzip
from pathlib import Path
import tempfile
import unittest
from fl_curiosity.upwork.dom_parser import (
    Catalogue,
    load,
    parse_card,
    parse_detail,
    client_fields,
    job_id,
)
from fl_curiosity.tests.paths import STATE_TESTS, UPWORK_FIXTURES

ROOT = UPWORK_FIXTURES
RUN = ROOT / "runs/slow-2026-09-25T14-56-44-126Z"


class DomTests(unittest.TestCase):
    def setUp(self):
        self.raw = {
            x["job_id"]: load(RUN / x["raw_file"]) for x in load(RUN / "queue.json")["items"]
        }

    def detail(self, suffix):
        return parse_detail(self.raw["~" + suffix])

    def test_actual_ten_price_fields(self):
        expected = [
            (10, 10, None),
            (31, 83, None),
            (None, None, 100),
            (None, None, 1500),
            (10, 20, None),
            (None, None, 150),
            (50, 150, None),
            (None, None, 150),
            (5, 15, None),
            (None, None, None),
        ]
        for d, e in zip(self.raw.values(), expected):
            with self.subTest(id=d["job_id"]):
                row = parse_detail(d)
                t = row["current_terms"]
                self.assertEqual((t["hourly_min"], t["hourly_max"], t["budget"]), e)
                self.assertIn(row["description"], d["main_text"])
                self.assertIsNone(row["published_at"])
                self.assertIsNone(row["job_payment_amount"])

    def test_historical_hourly_not_current_rate(self):
        r = self.detail("022103494793304601690")
        self.assertIsNone(r["current_terms"]["hourly_min"])
        self.assertEqual(r["client"]["historical_hourly_average"], 3.01)
        self.assertIn("Fixed-price $10.00", r["client_history_raw"])
        self.assertFalse(r["history_complete"])

    def test_fixed_budget_not_unit_price(self):
        for id, amount in [("022103496355017640319", 100), ("022103494787361272922", 150)]:
            r = self.detail(id)
            self.assertEqual(r["current_terms"]["budget"], amount)
            self.assertEqual(r["description_unit_prices"], [])

    def test_hourly_description_conflict_and_idempotent_reopen(self):
        with tempfile.TemporaryDirectory(dir=STATE_TESTS) as tmp:
            db = Path(tmp) / "db.sqlite"
            c = Catalogue(db)
            c.import_run(RUN)
            c.db.close()
            c = Catalogue(db)
            c.import_run(RUN)
            jobs = c.jobs()
            self.assertEqual(len(jobs), 10)
            self.assertEqual(sum(len(j["observations"]) for j in jobs), 20)
            j = next(j for j in jobs if j["job_id"] == "~022103495224040343935")
            self.assertTrue(
                any(x["field"] == "description_hourly_vs_structured" for x in j["conflicts"])
            )
            self.assertEqual(j["latest_detail"]["description_unit_prices"][0]["amount_min"], 8)
            # Old search captures omit method; absence must not invent authentication.
            self.assertTrue(
                all(
                    o["provenance"]["method"]
                    == ("authenticated_playwright_dom" if o["kind"] == "detail" else "unknown_dom")
                    for j in jobs
                    for o in j["observations"]
                )
            )
            c.db.close()

    def test_twenty_real_cards_and_aria_conflict(self):
        e = load(ROOT / "access-probe/search-interface-evidence-20260925.json")
        cards = [c for p in e["pages"] for c in p["cards"]]
        self.assertEqual(len(cards), 20)
        self.assertEqual(len({parse_card(c)["job_id"] for c in cards}), 20)
        d = e["detail_comparison"]
        card = parse_card(d["card"])
        client = client_fields(d["detail_snapshot"])
        self.assertEqual(card["client"]["rating"], 0)
        self.assertEqual(card["client"]["total_spent"]["value"], 0)
        self.assertEqual(client["rating"], 5)
        self.assertEqual(client["total_spent"]["value"], 20)
        self.assertEqual(client["total_hires"], 1)

    def test_unknown_vs_zero_and_rounded(self):
        q = load(RUN / "queue.json")
        c = parse_card(q["items"][0])
        self.assertEqual(c["client"]["total_spent"]["value"], 0)
        self.assertIsNone(self.detail("022103496149926194575")["client"]["total_spent"])
        c = parse_card(q["items"][2])
        self.assertTrue(c["client"]["total_spent"]["approximate"])
        self.assertTrue(c["client"]["total_spent"]["lower_bound"])

    def test_identity_and_incomplete_rejected(self):
        with self.assertRaises(ValueError):
            job_id(221034986206230693782)
        d = dict(next(iter(self.raw.values())))
        d["url"] = "https://www.upwork.com/jobs/~022123/"
        with self.assertRaises(ValueError):
            parse_detail(d)

    def test_extended_fields_from_real_detail(self):
        r = self.detail("022103496149926194575")
        self.assertIn("Ukraine", r["preferred_qualifications_raw"])
        self.assertIn("Describe your recent experience", r["screening_questions_raw"])
        self.assertIn("AI Video Generation", r["skills_raw"])
        self.assertEqual(r["activity"]["invites_sent"], 27)
        self.assertEqual(r["activity"]["unanswered_invites"], 26)
        self.assertEqual(r["client_attributes"]["hire_rate_percent"], 0)
        self.assertEqual(r["contract_attributes"]["experience_level"], "Expert")
        self.assertFalse(r["capture_completeness"]["expansion_finished"])

    def test_crawl_import_idempotence_and_integrity_error_ledger(self):
        with tempfile.TemporaryDirectory(dir=STATE_TESTS) as tmp:
            root = Path(tmp)
            rawdir = root / "raw"
            rawdir.mkdir()
            d = dict(next(iter(self.raw.values())), kind="detail")
            data = json.dumps(d, ensure_ascii=False).encode("utf-8")
            f = rawdir / (hashlib.sha256(data).hexdigest() + ".json")
            f.write_bytes(data)
            c = Catalogue(root / "db.sqlite")
            self.assertEqual(c.import_crawl(root), [])
            self.assertEqual(c.import_crawl(root), [])
            self.assertEqual(len(c.jobs()), 1)
            self.assertEqual(len(c.jobs()[0]["observations"]), 1)
            f.write_bytes(data + b" ")
            errors = c.import_crawl(root)
            self.assertEqual(errors[0]["error"], "Raw integrity failure")
            self.assertTrue((root / "normalization-errors.json").exists())
            c.db.close()
        d = dict(next(iter(self.raw.values())))
        d["main_text"] = "Challenge - Upwork"
        with self.assertRaises(ValueError):
            parse_detail(d)

    def test_gzip_crawl_real_detail(self):
        with tempfile.TemporaryDirectory(dir=STATE_TESTS) as tmp:
            root = Path(tmp)
            (root / "raw").mkdir()
            d = dict(next(iter(self.raw.values())), kind="detail")
            packed = gzip.compress(json.dumps(d).encode("utf-8"), mtime=0)
            f = root / "raw" / (hashlib.sha256(packed).hexdigest() + ".json.gz")
            f.write_bytes(packed)
            c = Catalogue(root / "db.sqlite")
            self.assertEqual(c.import_crawl(root), [])
            self.assertEqual(c.jobs()[0]["latest_detail"]["current_terms"]["hourly_min"], 10)
            c.db.close()


if __name__ == "__main__":
    unittest.main()
