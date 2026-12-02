import copy
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fl_parsing.fiverr import fiverr_search as search
from fl_parsing.tests.paths import FIVERR_FIXTURES


def html(page=1, more=True, gigs=None, query="video editing"):
    if gigs is None:
        gigs = [
            {
                "gig_id": page,
                "title": "Edit a video",
                "seller_name": "editor",
                "gig_url": "/editor/edit-video",
                "assets": [{"url": "https://example.com/image.jpg"}],
            }
        ]
    data = {
        "listingQuery": query,
        "listingAttributes": {"page": page, "pageSize": 48},
        "countryCode": "US",
        "currency": {"name": "USD"},
        "rawListingData": {"has_more": more, "num_found": 1000, "gigs": gigs},
        "listings": [{"gigs": gigs}],
    }
    return (
        '<script id="perseus-initial-props" type="application/json">'
        + json.dumps(data)
        + "</script>"
    )


class SearchTests(unittest.TestCase):
    def test_actual_saved_responses(self):
        for name, page in [
            ("20260930T130452Z", 1),
            ("20260930T130547Z", 2),
            ("20260930T131257Z", 3),
            ("20260930T131310Z", 4),
        ]:
            path = FIVERR_FIXTURES / "scraperapi-probes" / name / "response.sanitized.html"
            self.assertTrue(path.exists(), "Real fixture missing: " + str(path))
            data = search.parse_page(path.read_text(encoding="utf-8"), "video editing", page)
            self.assertEqual(len(data["gigs"]), 48)
            self.assertEqual(data["gigs"][0]["position_on_page"], 1)
            self.assertEqual(data["gigs"][-1]["position_on_page"], 48)
            self.assertTrue(all(g["source"].get("seller_img") for g in data["gigs"]))

    def test_empty_is_only_terminal_when_explicit(self):
        self.assertEqual(
            search.parse_page(html(more=False, gigs=[]), "video editing", 1)["gigs"], []
        )
        with self.assertRaisesRegex(search.PageError, "empty_but_has_more"):
            search.parse_page(html(gigs=[]), "video editing", 1)
        with self.assertRaisesRegex(search.PageError, "missing_search_payload"):
            search.parse_page("<h1>Loading</h1>", "video editing", 1)

    def test_wrong_page_query_and_challenge(self):
        for source, error in [
            (html(page=1), "page_mismatch"),
            (html(page=2, query="wrong"), "query_mismatch"),
            ("<h1>Complete the task</h1>", "challenge"),
        ]:
            with self.assertRaisesRegex(search.PageError, error):
                search.parse_page(source, "video editing", 2)

    def test_missing_schema_not_zero_results(self):
        with self.assertRaises(search.PageError):
            search.parse_page('<script id="perseus-initial-props">{}</script>', "video editing", 1)

    def test_preserve_positions_and_source(self):
        gig = {
            "gig_id": 7,
            "title": "Title",
            "seller_name": "editor",
            "gig_url": "/editor/edit-video",
            "new_unknown_field": {"x": 1},
        }
        result = search.parse_page(html(gigs=[gig, gig]), "video editing", 1)
        self.assertEqual(len(result["gigs"]), 2)
        self.assertEqual(result["gigs"][1]["position_on_page"], 2)
        self.assertEqual(result["gigs"][0]["source"], gig)

    def test_opencode_fields_do_not_invent_currency_or_lose_zero(self):
        fields = search.listing_fields(
            {"price_i": 0, "buying_review_rating_count": 0, "is_pro": False}
        )
        self.assertEqual(fields["price"], 0)
        self.assertEqual(fields["reviews"], 0)
        self.assertIs(fields["is_pro"], False)
        self.assertIsNone(fields["currency"])
        self.assertIsNone(fields["rating"])

    def test_media_provenance_and_placeholders(self):
        refs = search.media_references(
            {
                "assets": [{"image": "https://cdn.example/a.png"}],
                "filtered_delivery_attachments": [
                    {"image_url": "https://cdn.example/PLACEHOLDER/b.png"}
                ],
                "seller_img": "https://cdn.example/avatar.png",
            }
        )
        self.assertEqual(len(refs), 2)
        self.assertEqual(refs[0]["scope"], "gig_gallery")
        self.assertEqual(refs[1]["scope"], "delivered_work")
        self.assertTrue(refs[1]["requires_resolution"])
        self.assertFalse(refs[0]["download_verified"])

    def test_repeated_page_not_success(self):
        p1 = search.parse_page(html(), "video editing", 1)
        p2 = copy.deepcopy(p1)
        p2["page"] = 2
        self.assertEqual(search.boundary({1: p1, 2: p2}), (2, "repeated_page", False))
        p2["has_more"] = False
        self.assertIsNone(search.boundary({2: p2}))

    def config(self, limit=4):
        return {
            "query": "video editing",
            "max_pages": limit,
            "workers": 3,
            "country": "us",
            "session_number": 123,
            "attempts": 1,
            "timeout": 10,
            "safety_pages": 10,
        }

    def test_parallel_persistence_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            active = 0
            peak = 0
            guard = threading.Lock()
            calls = []

            def fetch(q, page, config, key, run):
                nonlocal active, peak
                with guard:
                    calls.append(page)
                    active += 1
                    peak = max(peak, active)
                time.sleep(0.04)
                data = search.parse_page(html(page=page), q, page)
                search.write_json(run / "pages" / f"{page:05d}.json", data)
                with guard:
                    active -= 1
                return {"ok": True, "page": page, "data": data}

            rows, status = search.collect(self.config(), "", root, fetch)
            self.assertGreater(peak, 1)
            self.assertEqual([r["page"] for r in rows], [1, 2, 3, 4])
            self.assertTrue(status["complete"])
            before = calls[:]
            search.collect(self.config(), "", root, fetch)
            self.assertEqual(before, calls)

    def test_failed_gap_resumes_only_missing_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls = []

            def fetch(q, page, config, key, run):
                calls.append(page)
                if page == 2 and calls.count(2) == 1:
                    return {"ok": False, "page": 2, "error": "timeout"}
                data = search.parse_page(html(page=page), q, page)
                search.write_json(run / "pages" / f"{page:05d}.json", data)
                return {"ok": True, "page": page, "data": data}

            _, status = search.collect(self.config(3), "", root, fetch)
            self.assertFalse(status["complete"])
            rows, status = search.collect(self.config(3), "", root, fetch)
            self.assertTrue(status["complete"])
            self.assertEqual(calls.count(1), 1)
            self.assertEqual(calls.count(3), 1)
            self.assertEqual(calls.count(2), 2)

    def test_terminal_page_excludes_speculation_but_counts_cost(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def fetch(q, page, config, key, run):
                data = search.parse_page(html(page=page, more=page < 2), q, page)
                search.write_json(run / "attempts" / f"{page}.json", {"credits": 10})
                return {"ok": True, "page": page, "data": data}

            rows, status = search.collect(self.config(None), "", root, fetch)
            self.assertEqual([r["page"] for r in rows], [1, 2])
            self.assertEqual(status["stop_reason"], "source_end")
            self.assertEqual(status["speculative_pages_excluded"], [3, 4])
            self.assertEqual(search.cost_report(root)["known_credits"], 40)

    def test_unknown_cost_and_no_secret_in_network_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(
                search,
                "request_page",
                side_effect=search.requests.ConnectionError(
                    "https://api.scraperapi.com/?api_key=SECRET"
                ),
            ):
                result = search.fetch_page("video editing", 1, self.config(), "SECRET", root)
            self.assertFalse(result["ok"])
            self.assertNotIn("SECRET", "".join(p.read_text() for p in root.rglob("*.json")))
            cost = search.cost_report(root)
            self.assertFalse(cost["cost_complete"])
            self.assertEqual(cost["attempts_without_cost"], 1)

    def test_real_ai_fields_media_and_visible_currency(self):
        folder = FIVERR_FIXTURES / "search-runs" / "20260930T145109Z-bb526bef-81d342" / "responses"
        data = search.parse_page_research(
            sorted(folder.glob("00001-*.html"))[0].read_text(encoding="utf-8"), "ai video", 1
        )
        row = next(g for g in data["gigs"] if g["gig_id"] == 463848374)
        self.assertEqual(row["title"], "produce cinematic ai videos")
        self.assertEqual(row["seller_url"], "https://www.fiverr.com/levmusic")
        self.assertEqual(row["recommended_package"]["duration"], 7)
        self.assertEqual(row["recommended_package"]["price"], 395)
        self.assertEqual(row["display_currency"], "USD")
        self.assertTrue(any("$395" in v for v in row["display_price_texts"]))
        self.assertTrue(
            any(d["title"] == "I will produce cinematic ai videos" for d in row["card_displays"])
        )
        self.assertEqual(row["raw_search_hit"]["pk_i"], 463848374)
        self.assertTrue(
            any(
                m["kind"] == "video_stream" and not m["requires_resolution"]
                for m in row["media_references"]
            )
        )
        self.assertTrue(any(m["requires_resolution"] for m in row["media_references"]))
        self.assertIsNone(row["description"])
        self.assertEqual(
            data["page_metadata"]["subCategoryData"]["category"]["name"], "Video & Animation"
        )
        self.assertNotIn("userData", data["page_metadata"])
        self.assertNotIn("listingAttributes", data["page_metadata"])
        self.assertTrue(data["supplementary_gigs"])
        self.assertTrue(
            all(
                g["position_on_page"] is None and g["section"] == "choice_modality"
                for g in data["supplementary_gigs"]
            )
        )

    def test_untrusted_external_details_url_rejected(self):
        gig = {
            "gig_id": 1,
            "title": "x",
            "seller_name": "x",
            "gig_url": "https://www.fiverr.com.evil.test/x/y",
        }
        with self.assertRaisesRegex(search.PageError, "invalid_field:.*gig_url"):
            search.parse_page(html(gigs=[gig]), "video editing", 1)


if __name__ == "__main__":
    unittest.main()
