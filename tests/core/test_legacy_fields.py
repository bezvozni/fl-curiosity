"""Regression checks for normalization recovered from legacy code."""

import copy
import json
from pathlib import Path
import unittest

from fl_curiosity import fiverr, upwork, freelancehunt
from fl_curiosity.model import ParseError
from fl_curiosity.upwork.parser import money_display, price_mentions
from fl_curiosity.tests.paths import CORE_FIXTURES

FIXTURES = CORE_FIXTURES


class LegacyFieldTests(unittest.TestCase):
    def test_freelancehunt_detail_must_match_requested_project(self):
        data = {
            "data": {
                "type": "project",
                "id": 31,
                "attributes": {
                    "name": "Video project",
                    "description": "Brief",
                    "budget": None,
                    "bid_count": 0,
                },
            }
        }
        body = json.dumps(data).encode()
        matching = freelancehunt.BASE + "/projects/31"
        record = freelancehunt.parse(body, matching, "detail").records[0]
        self.assertEqual(record.id, "31")
        self.assertEqual(record.data["attributes"]["bid_count"], 0)
        self.assertIsNone(record.data["attributes"]["budget"])
        with self.assertRaisesRegex(ParseError, "identity mismatch"):
            freelancehunt.parse(body, freelancehunt.BASE + "/projects/32", "detail")

    def test_fiverr_categories_packages_and_optional_values(self):
        data = json.loads((FIXTURES / "fiverr-gig-20261001.json").read_bytes())
        fields = (
            fiverr.parse(json.dumps(data).encode(), "https://www.fiverr.com/editor/video", "detail")
            .records[0]
            .data["normalized"]
        )
        self.assertEqual([row["id"] for row in fields["categories"]], ["20", "99"])
        self.assertEqual(fields["categories"][1]["parent_id"], "20")
        self.assertEqual(fields["packages"], data["packages"])
        self.assertFalse(fields["reviews_complete"])

    def test_fiverr_review_identity_and_media_scope(self):
        data = {
            "general": {"gigId": 1, "gigTitle": "Video", "sellerId": 2},
            "seller": {"user": {"id": 2, "name": "editor"}},
            "reviews": {
                "gig_id": 1,
                "reviews": [{"id": 3, "gig_id": 1, "rating": 0, "comment": ""}],
            },
            "gallery": {
                "slides": [
                    {
                        "slide": {
                            "isWorkSample": True,
                            "media": {"big": "https://cdn.example/PLACEHOLDER.jpg"},
                        }
                    }
                ]
            },
        }

        def parse(value):
            return fiverr.parse(
                json.dumps(value).encode(), "https://www.fiverr.com/editor/video", "detail"
            ).records[0]

        fields = parse(data).data["normalized"]
        self.assertEqual(fields["reviews"][0]["rating"], 0)
        self.assertEqual(fields["reviews"][0]["comment"], "")
        self.assertEqual(fields["media_references"][0]["scope"], "delivered_work")
        self.assertTrue(fields["media_references"][0]["requires_resolution"])
        changed = copy.deepcopy(data)
        changed["reviews"]["reviews"][0]["gig_id"] = 9
        with self.assertRaisesRegex(ParseError, "review_gig_mismatch"):
            parse(changed)
        changed = copy.deepcopy(data)
        changed["seller"]["user"]["id"] = 9
        with self.assertRaisesRegex(ParseError, "seller_identity_mismatch"):
            parse(changed)

    def test_fiverr_category_query_does_not_become_search_text(self):
        self.assertEqual(
            fiverr.start_url("category:video-animation/video-editing"),
            "https://www.fiverr.com/categories/video-animation/video-editing?page=1",
        )
        with self.assertRaises(ParseError):
            fiverr.start_url("category:../video")

    def test_upwork_historical_spend_zero_and_approximation(self):
        zero = money_display("$0")
        self.assertEqual(zero["value"], 0)
        self.assertFalse(zero["approximate"])
        rounded = money_display("$1.2K+")
        self.assertEqual(rounded["value"], 1200)
        self.assertTrue(rounded["lower_bound"])
        self.assertIsNone(rounded["currency"])

    def test_description_unit_price_does_not_become_fixed_budget(self):
        prices, mentions = price_mentions("Budget $150. Pay $8 per video.")
        self.assertEqual(len(prices), 1)
        self.assertEqual(prices[0]["amount_min"], 8)
        self.assertEqual(len(mentions), 2)
        card = {
            "cards": [
                {
                    "url": "https://www.upwork.com/jobs/~01",
                    "title": "Editor",
                    "raw_text": "Fixed-price\n\nBudget $150. Pay $8 per video.",
                }
            ]
        }
        result = upwork.parse(json.dumps(card).encode(), upwork.start_url()).records[0]
        self.assertIsNone(result.data["current_terms"]["budget"])
        self.assertIsNone(result.data["normalized"]["current_terms"]["budget"])

    def test_original_dom_detail_does_not_require_later_kind_field(self):
        url = "https://www.upwork.com/jobs/~01"
        # September DOM captures identify their acquisition method but have no kind.
        saved = {
            "method": "authenticated_playwright_dom",
            "job_id": "~01",
            "url": url,
            "title": "Video editor",
            "main_text": "Video editor\nSummary\nEdit video.\n$150\nFixed-price\nSkills and Expertise\nVideo Editing\nActivity on this job\nHires: 0\nAbout the client\n$0 total spent\n0 hires",
        }
        record = upwork.parse(json.dumps(saved).encode(), url, "detail").records[0]
        self.assertEqual(record.description, "Edit video.")
        self.assertEqual(record.data["current_terms"]["budget"], 150)
        self.assertEqual(record.data["normalized"]["client"]["total_spent"]["value"], 0)
        self.assertFalse(record.data["normalized"]["history_complete"])


if __name__ == "__main__":
    unittest.main()
