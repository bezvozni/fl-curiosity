import copy
import json
import re
import unittest
from pathlib import Path
from fl_curiosity.upwork.parse_web import parse_snapshot, deduplicate, csv_value
from fl_curiosity.tests.paths import UPWORK_FIXTURES

ROOT = UPWORK_FIXTURES


def fixture(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8-sig"))


class RealPages(unittest.TestCase):
    def test_card_unit_client_hires_and_zero_separate(self):
        row = parse_snapshot(fixture("price-conflict.web.json"))
        self.assertEqual(row["card_budget"], 200)
        self.assertEqual(row["description_unit_prices"][0]["amount_min"], 3)
        self.assertEqual(row["description_unit_prices"][0]["unit_raw"], "project")
        self.assertEqual(row["interviewing"], 0)
        self.assertIsNone(row["job_hires"])
        self.assertEqual(row["client_total_hires"], 45)
        self.assertIsNone(row["job_payment_amount"])
        self.assertIsNone(row["published_at"])
        self.assertNotIn("Fixed-price", row["description"])

    def test_hourly_real_page(self):
        row = parse_snapshot(fixture("hourly.web.json"))
        self.assertEqual((row["hourly_min"], row["hourly_max"]), (10, 27))
        self.assertIsNone(row["card_budget"])
        self.assertEqual(row["job_hires"], 3)
        self.assertEqual(row["proposals_raw"], "5 to 10")
        self.assertIn("DaVinci Resolve", row["skills"])

    def test_errors_and_partial_pages_not_jobs(self):
        data = fixture("price-conflict.web.json")
        data["tool_result"] = "403 Challenge - Upwork. Enable JavaScript and cookies."
        with self.assertRaises(ValueError):
            parse_snapshot(data)
        data = fixture("price-conflict.web.json")
        data["tool_result"] = data["tool_result"].split("##### About the client")[0]
        with self.assertRaises(ValueError):
            parse_snapshot(data)

    def test_ids_deduped_reposts_flagged_not_merged(self):
        row = parse_snapshot(fixture("price-conflict.web.json"), "a")
        other = copy.deepcopy(row)
        other["job_id"] = "different_id"
        other["source_file"] = "b"
        rows = deduplicate([row, row, other])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["observation_count"], 2)
        self.assertEqual(rows[0]["possible_repost_ids"], ["different_id"])

    def test_csv_unsafe_text_and_zero(self):
        self.assertEqual(csv_value("=1+1"), "'=1+1")
        self.assertEqual(csv_value(0), 0)
        self.assertEqual(csv_value(None), "")

    def test_manually_annotated_collected_pages(self):
        spec = json.loads((ROOT / "fixture-expectations.json").read_text(encoding="utf-8-sig"))
        mapping = {
            "payment_model": "contract_model",
            "card_fixed_budget": "card_budget",
            "card_hourly_min": "hourly_min",
            "card_hourly_max": "hourly_max",
            "job_proposals": "proposals_raw",
            "job_interviewing": "interviewing",
            "client_lifetime_hires": "client_total_hires",
        }
        for case in spec["fixtures"]:
            with self.subTest(job=case["id"]):
                data = json.loads((ROOT / case["raw_file"]).read_text(encoding="utf-8-sig"))
                row = parse_snapshot(data)
                expected = case["expected"]
                for old, new in mapping.items():
                    if old in expected:
                        self.assertEqual(row[new], expected[old])
                self.assertEqual(row["title"], expected["title"])
                self.assertEqual(row["job_hires"], expected["job_hires"])
                self.assertEqual(row["date_in_source_title"], expected["source_title_posted_date"])
                if expected["description_unit_price"] is not None:
                    self.assertEqual(
                        row["description_unit_prices"][0]["amount_min"],
                        expected["description_unit_price"],
                    )
                else:
                    self.assertEqual(row["description_unit_prices"], [])
        monthly = parse_snapshot(
            json.loads(
                (ROOT / "raw-web/022101364820147698019.web.json").read_text(encoding="utf-8-sig")
            )
        )
        self.assertEqual(monthly["description_unit_prices"][0]["qualifier"], "up_to")

    def test_client_singular_hire_is_not_job_hire(self):
        row = parse_snapshot(
            json.loads(
                (ROOT / "raw-web/022097014568034643290.web.json").read_text(encoding="utf-8-sig")
            )
        )
        self.assertEqual(row["client_total_hires"], 1)
        self.assertIsNone(row["job_hires"])

    def test_missing_activity_does_not_consume_client_as_skills(self):
        data = fixture("price-conflict.web.json")
        text = data["tool_result"]
        a = text.index("L267:")
        b = text.index("L281:")
        data["tool_result"] = text[:a] + text[b:]
        # Model an actual page without activity, not a retrieval missing lines.
        counter = iter(range(len(re.findall(r"\bL\d+:", data["tool_result"]))))
        data["tool_result"] = re.sub(
            r"\bL\d+:", lambda _: f"L{next(counter)}:", data["tool_result"]
        )
        row = parse_snapshot(data)
        self.assertIsNone(row["job_hires"])
        self.assertIsNone(row["interviewing"])
        self.assertEqual(row["skills"], ["Video Editing", "Video Post-Editing"])

    def test_interior_missing_price_line_is_rejected(self):
        data = json.loads(
            (ROOT / "raw-web/022096441673572932735.web.json").read_text(encoding="utf-8-sig")
        )
        data["tool_result"] = re.sub(r"(?m)^L249:.*\n", "", data["tool_result"])
        with self.assertRaisesRegex(ValueError, "Non-contiguous"):
            parse_snapshot(data)


if __name__ == "__main__":
    unittest.main()
