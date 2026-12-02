import gzip
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout, closing
from unittest.mock import Mock, patch
from urllib.parse import urlsplit, parse_qs
from fl_parsing.fiverr.fiverr_contracts import write_json, read_json
from fl_parsing.fiverr.parser import parse_category, category_path
from fl_parsing.fiverr.fiverr_categories import collect, validate
from fl_parsing.tests.paths import FIVERR_FIXTURES

BASE = FIVERR_FIXTURES
CAT = "/categories/video-animation/video-editing"


def body(page=1, gid=1, has_more=True, cat=CAT):
    data = {
        "listingAttributes": {"page": page},
        "rawListingData": {"has_more": has_more, "next_page_offset": 0},
        "listings": [
            {
                "gigs": [
                    {
                        "gig_id": gid,
                        "gig_url": "/seller/edit-video",
                        "seller_name": "seller",
                        "title": "Edit video",
                    }
                ]
            }
        ],
    }
    return (
        '<link rel="canonical" href="https://www.fiverr.com'
        + cat
        + '"><script id="perseus-initial-props">'
        + json.dumps(data)
        + "</script>"
    )


class CategoryTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.config = {
            "schema_version": 1,
            "collection_id": "test-category",
            "created_at": "2026-10-02T00:00:00Z",
            "provider": "decodo",
            "country": "us",
            "timeout": 10,
            "session_number": 1,
            "workers": 2,
            "max_pages_per_category": 10,
            "max_requests": 3,
            "target_unique": 3,
            "description": "Test category collection",
            "database": str(self.root / "test.sqlite"),
            "categories": [{"path": CAT, "name": "Video Editing"}],
        }

    def requester(self, target, config, credential):
        parts = urlsplit(target)
        page = int(parse_qs(parts.query)["page"][0])
        text = body(page=page, gid=page, cat=parts.path)
        return Mock(status_code=200, headers={}, content=text.encode(), text=text)

    def run_collect(self, **kwargs):
        with redirect_stdout(io.StringIO()):
            return collect(self.config, self.root, credential="test", **kwargs)

    def test_continuation_reuses_verified_cards_without_fetching(self):
        first = self.run_collect(requester=self.requester)
        self.assertTrue(first["complete"])
        previous = self.root / "cards.json"
        from fl_parsing.fiverr.fiverr_categories import baseline

        cfg = {**self.config, "baseline_cards": str(previous)}
        saved = baseline(cfg, self.root / "continuation")
        self.assertEqual(len(saved["cards"]), 3)
        self.assertEqual(saved["source_cards"], str(previous))
        data = read_json(previous)
        data["results"][0]["gig_id"] = "999999999"
        write_json(previous, data)
        with self.assertRaisesRegex(ValueError, "baseline_gig_missing"):
            baseline(cfg, self.root / "bad-continuation")

    def test_real_response_and_strict_identity(self):
        p = BASE / "category-vertical-video-20261002.html.gz"
        with gzip.open(p, "rt", encoding="utf-8") as f:
            html = f.read()
        data = parse_category(html, CAT, 1)
        self.assertEqual(len(data["gigs"]), 48)
        self.assertTrue(data["has_more"])
        self.assertEqual(data["category_ids"]["categoryId"], "20")
        with self.assertRaisesRegex(Exception, "page_mismatch"):
            parse_category(html, CAT, 2)
        with self.assertRaisesRegex(Exception, "category_identity_mismatch"):
            parse_category(html, CAT + "-wrong", 1)
        with self.assertRaisesRegex(Exception, "missing_field"):
            parse_category(
                body()
                .replace('"title": "Edit video", ', "")
                .replace(', "title": "Edit video"', ""),
                CAT,
                1,
            )

    def test_target_resume_and_provenance(self):
        fetch = Mock(side_effect=self.requester)
        first = self.run_collect(requester=fetch)
        self.assertTrue(first["complete"])
        self.assertEqual(fetch.call_count, 3)
        again = self.run_collect(requester=Mock(side_effect=AssertionError("no replay network")))
        self.assertEqual(first["collection_id"], again["collection_id"])
        with closing(sqlite3.connect(self.config["database"])) as db:
            self.assertEqual(db.execute("select count(*) from gigs").fetchone()[0], 3)
            self.assertEqual(db.execute("pragma foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("select count(*) from gig_categories").fetchone()[0], 3)
            self.assertEqual(
                db.execute(
                    "select count(*) from observations where json_extract(context_json,'$.collection_id')='test-category'"
                ).fetchone()[0],
                3,
            )

    def test_parallel_budget_is_hard_limit(self):
        self.config.update(target_unique=100, workers=2)
        self.config["categories"].append({"path": CAT + "-other", "name": "Other"})
        fetch = Mock(side_effect=self.requester)
        result = self.run_collect(requester=fetch)
        self.assertEqual(fetch.call_count, 3)
        self.assertEqual(result["requests_reserved"], 3)
        self.assertEqual(result["stop_reason"], "request_budget_exhausted")
        self.assertFalse(result["complete"])

    def test_repeated_page_stops_without_losing_observations(self):
        def same(target, config, credential):
            page = int(parse_qs(urlsplit(target).query)["page"][0])
            text = body(page=page)
            return Mock(status_code=200, headers={}, content=text.encode(), text=text)

        result = self.run_collect(requester=same)
        self.assertEqual(result["unique_gigs"], 1)
        self.assertEqual(result["successful_pages"], 2)
        self.assertEqual(result["categories"][CAT]["closed"], "repeated_page")
        with closing(sqlite3.connect(self.config["database"])) as db:
            self.assertEqual(db.execute("select count(*) from gigs").fetchone()[0], 2)

    def test_unknown_attempt_does_not_retry(self):
        write_json(
            self.root / "attempts/00001.json",
            {"slot": 1, "category_path": CAT, "page": 1, "state": "started"},
        )
        result = self.run_collect(requester=Mock(side_effect=AssertionError("no retry")))
        self.assertEqual(result["stop_reason"], "error")
        self.assertEqual(result["requests_reserved"], 1)
        self.assertEqual(result["error"], "request_status_unknown_no_automatic_retry")

    def test_validate_before_spending(self):
        validate(self.config)
        for bad in (
            "https://evil.example/categories/x/y",
            "/categories/x/y?token=foo",
            "/categories/../y",
        ):
            with self.assertRaises(ValueError):
                category_path(bad)
        self.config["max_requests"] = True
        with self.assertRaises(ValueError):
            validate(self.config)

    def test_provider_613_is_not_a_successful_empty_page(self):
        text = '{"status":"failed","status_code":613}'
        requester = Mock(
            return_value=Mock(status_code=200, headers={}, content=text.encode(), text=text)
        )
        with patch("fl_parsing.fiverr.fiverr_categories.time.time", return_value=2000000000):
            result = self.run_collect(requester=requester)
        self.assertEqual(requester.call_count, 2)
        self.assertEqual(result["unique_gigs"], 0)
        self.assertEqual(result["categories"][CAT]["closed"], "page_failed_twice")
        self.assertEqual(result["categories"][CAT]["last_failure"], "provider_613")

    def test_live_alias_does_not_count_a_second_category(self):
        self.config["categories"].append({"path": CAT + "-alias", "name": "Alias"})

        def requester(target, config, credential):
            page = int(parse_qs(urlsplit(target).query)["page"][0])
            text = body(page=page, has_more=False)
            return Mock(status_code=200, headers={}, content=text.encode(), text=text)

        result = self.run_collect(requester=requester)
        self.assertEqual(result["unique_gigs"], 1)
        self.assertEqual(
            result["categories"][CAT + "-alias"]["closed"], "redirected_to_selected_category"
        )


if __name__ == "__main__":
    unittest.main()
