"""Recovery regressions: real saved contracts plus identity/failure boundaries."""

import json
from pathlib import Path
import unittest
from urllib.parse import parse_qs, urlsplit

from fl_curiosity import fiverr, upwork
from fl_curiosity.model import BlockedError, ParseError
from fl_curiosity.tests.paths import CORE_FIXTURES

FIXTURES = CORE_FIXTURES


class UpworkTests(unittest.TestCase):
    def test_saved_real_listing(self):
        page = upwork.parse(
            (FIXTURES / "upwork-cards-20260925.json").read_bytes(), upwork.start_url()
        )
        self.assertEqual(len(page.records), 2)
        record = page.records[0]
        self.assertEqual(record.id, "~022102049700543858836")
        self.assertEqual(record.data["current_terms"]["budget"], 7)
        self.assertTrue(record.title.startswith("Canva slideshow"))
        self.assertEqual([r.kind for r in page.followups], ["detail", "detail"])

    def test_html_listing_and_next_page(self):
        body = b"""<main><article data-test="job-tile"><h2><a href="/jobs/Title_~123">Editor</a></h2><div data-test="job-description-text">Brief</div></article>
        <a rel="next" href="?sort=recency&q=video&page=2">Next</a></main>"""
        page = upwork.parse(body, upwork.start_url("video"))
        self.assertEqual(page.records[0].url, "https://www.upwork.com/jobs/~123")
        self.assertEqual(page.records[0].description, "Brief")
        self.assertEqual(
            page.followups[-1].url,
            "https://www.upwork.com/nx/search/jobs/?sort=recency&q=video&page=2",
        )

    def test_json_ld_detail(self):
        body = b"""<link rel="canonical" href="https://www.upwork.com/jobs/~123"><script type="application/ld+json">{"@type":"JobPosting","title":"Editor","description":"<p>Edit one video.</p>","datePosted":"2026-11-20","url":"https://www.upwork.com/jobs/~123"}</script>"""
        record = upwork.parse(body, "https://www.upwork.com/jobs/~123", "detail").records[0]
        self.assertEqual(record.description, "Edit one video.")
        self.assertEqual(record.published_at, "2026-11-20")

    def test_description_price_is_not_contract_budget(self):
        body = b"""<main><h1>Editor</h1><p>Summary</p><p>Budget discussions include $999 per month.</p><p>$50</p><p>Fixed-price</p><p>Skills and Expertise</p><p>Editing</p><p>About the client</p></main>"""
        record = upwork.parse(body, "https://www.upwork.com/jobs/~123", "detail").records[0]
        self.assertEqual(record.data["current_terms"]["budget"], 50)
        self.assertIn("$999", record.description)

    def test_identity_mismatch_fails(self):
        body = b'<link rel="canonical" href="https://www.upwork.com/jobs/~456"><main></main>'
        with self.assertRaisesRegex(ParseError, "identity_mismatch"):
            upwork.parse(body, "https://www.upwork.com/jobs/~123", "detail")

    def test_challenge_and_unknown_shell_fail(self):
        with self.assertRaises(BlockedError):
            upwork.parse(b"<title>Challenge - Upwork</title>", upwork.start_url())
        with self.assertRaises(ParseError):
            upwork.parse(b"<main><h1>Find jobs</h1></main>", upwork.start_url())

    def test_external_pagination_fails(self):
        body = b'<article><a href="/jobs/~123">Editor</a></article><a rel="next" href="https://evil.example/nx/search/jobs/?page=2">Next</a>'
        with self.assertRaisesRegex(ParseError, "pagination_target_invalid"):
            upwork.parse(body, upwork.start_url("video"))

    def test_real_public_directory_discovers_categories_not_jobs(self):
        page = upwork.parse(
            (FIXTURES / "upwork-directory-20261120.html").read_bytes(), upwork.start_url()
        )
        self.assertEqual(page.records, [])
        self.assertEqual(len(page.followups), 4)
        self.assertEqual(
            page.followups[0].url, "https://www.upwork.com/freelance-jobs/3d-visualizations/"
        )
        self.assertTrue(all(r.kind == "listing" for r in page.followups))

    def test_public_directory_rejects_external_category(self):
        body = b'<main><h1>Find the best freelance jobs</h1><a class="links-list-anchor" href="https://evil.example/freelance-jobs/python/">Python</a></main>'
        with self.assertRaisesRegex(ParseError, "invalid_upwork_category_url"):
            upwork.parse(body, upwork.start_url())

    def test_saved_real_public_category_is_explicit_sample(self):
        page = upwork.parse(
            (FIXTURES / "upwork-public-category-20261120.html").read_bytes(),
            upwork.start_url("category:video-editing"),
        )
        self.assertEqual(len(page.records), 2)
        record = page.records[0]
        self.assertEqual(record.id, "~022123366118143842974")
        self.assertTrue(record.description.startswith("- Edit short-form videos"))
        self.assertEqual(record.data["scope"], "public_category_sample")
        self.assertEqual(record.data["reported_total"], 6812)
        self.assertFalse(record.data["full_catalogue_complete"])
        self.assertIn("/freelance-jobs/apply/", page.followups[0].url)
        self.assertEqual(page.records[1].data["current_terms"]["budget"], 500)
        self.assertTrue(all(r.kind == "detail" for r in page.followups))

    def test_category_selection_requires_explicit_prefix(self):
        self.assertEqual(upwork.start_url(), "https://www.upwork.com/freelance-jobs/")
        self.assertEqual(
            upwork.start_url("category:video-editing"),
            "https://www.upwork.com/freelance-jobs/video-editing/",
        )
        self.assertIn("/nx/search/jobs/", upwork.start_url("video-editing"))

    def test_public_category_without_sample_contract_fails(self):
        with self.assertRaisesRegex(ParseError, "public_category_scope_missing"):
            upwork.parse(
                b'<article><a href="/jobs/~1">Editor</a></article>',
                upwork.start_url("category:video-editing"),
            )

    def test_html_card_description_budget_is_not_contract_price(self):
        body = b'<article><a href="/jobs/~1">Editor</a><div data-test="job-description">Discuss Est. budget: $999 with us.</div></article>'
        record = upwork.parse(body, upwork.start_url("video")).records[0]
        self.assertIsNone(record.data["current_terms"]["budget"])


class FiverrTests(unittest.TestCase):
    def test_real_directory_discovers_listing_categories(self):
        page = fiverr.parse(
            (FIXTURES / "fiverr-directory-20261121.html").read_bytes(),
            "https://www.fiverr.com/categories",
        )
        self.assertEqual(page.records, [])
        self.assertEqual(len(page.followups), 8)
        self.assertEqual(
            page.followups[0].url,
            "https://www.fiverr.com/categories/graphics-design/creative-logo-design?page=1",
        )
        self.assertTrue(all(r.kind == "listing" for r in page.followups))
        self.assertEqual(
            page.followups[-1].url,
            fiverr.start_url("category:programming-tech/software-development/CRM-Development"),
        )
        self.assertNotIn(
            "https://www.fiverr.com/categories/graphics-design?page=1",
            [r.url for r in page.followups],
        )

    def test_directory_rejects_external_links_and_unknown_shell(self):
        body = (FIXTURES / "fiverr-directory-20261121.html").read_bytes()
        with self.assertRaisesRegex(ParseError, "invalid_fiverr_url"):
            fiverr.parse(
                body.replace(
                    b"/categories/graphics-design/creative-logo-design",
                    b"https://evil.example/categories/logo",
                ),
                "https://www.fiverr.com/categories",
            )
        with self.assertRaises(ParseError):
            fiverr.parse(b"<h2>Services</h2>", "https://www.fiverr.com/categories")

    def test_directory_requires_identity_and_valid_category_path(self):
        body = (FIXTURES / "fiverr-directory-20261121.html").read_bytes()
        with self.assertRaisesRegex(ParseError, "directory_identity_mismatch"):
            fiverr.parse(
                body.replace(
                    b'https://www.fiverr.com/categories"',
                    b'https://www.fiverr.com/categories/other"',
                ),
                "https://www.fiverr.com/categories",
            )
        for path in (b"/categories/../account", b"/categories/logo?foo=bar"):
            with (
                self.subTest(path=path),
                self.assertRaisesRegex(ParseError, "directory_category_invalid"),
            ):
                fiverr.parse(
                    body.replace(b"/categories/graphics-design/creative-logo-design", path),
                    "https://www.fiverr.com/categories",
                )

    def test_saved_real_category_page_only_preserves_native_cursor(self):
        body = (FIXTURES / "fiverr-category-20261002.json").read_bytes()
        url = json.loads(body)["_fixture_url"]
        page = fiverr.parse(body, url)
        self.assertEqual(len(page.records), 2)
        self.assertEqual(page.records[0].id, "398528817")
        next_query = parse_qs(urlsplit(page.followups[-1].url).query)
        self.assertEqual(next_query["page"], ["18"])
        self.assertNotIn("offset", next_query)
        self.assertEqual(json.loads(body)["rawListingData"]["next_page_offset"], -321)
        self.assertEqual(page.records[0].data["reported_total"], 67969)

    def test_saved_real_gig(self):
        body = (FIXTURES / "fiverr-gig-20261001.json").read_bytes()
        record = fiverr.parse(
            body, "https://www.fiverr.com/user173/edit-your-tiktok-videos", "detail"
        ).records[0]
        self.assertEqual(record.id, "284708838")
        self.assertIn("TikTok", record.description)
        self.assertIn("packages", record.data["source"])
        self.assertFalse(record.data["all_reviews"])

    def test_page_mismatch_fails(self):
        body = (FIXTURES / "fiverr-category-20261002.json").read_bytes()
        with self.assertRaisesRegex(ParseError, "page_mismatch"):
            fiverr.parse(
                body, "https://www.fiverr.com/categories/video-animation/video-editing?page=1"
            )

    def test_challenge_is_not_empty_success(self):
        with self.assertRaises(BlockedError):
            fiverr.parse(b'<div id="px-captcha"></div>', fiverr.start_url())
        with self.assertRaisesRegex(ParseError, "server_json_missing"):
            fiverr.parse(b"<h1>Fiverr</h1>", fiverr.start_url())

    def test_html_canonical_mismatch_fails(self):
        data = json.loads((FIXTURES / "fiverr-category-20261002.json").read_bytes())
        body = (
            '<link rel="canonical" href="https://www.fiverr.com/categories/other/wrong"><script id="perseus-initial-props">'
            + json.dumps(data)
            + "</script>"
        ).encode()
        with self.assertRaisesRegex(ParseError, "identity_mismatch"):
            fiverr.parse(body, data["_fixture_url"])

    def test_empty_page_requires_end_marker(self):
        data = {
            "listingAttributes": {"page": 1},
            "rawListingData": {"has_more": True, "next_page_offset": 0},
            "listings": [{"gigs": []}],
        }
        with self.assertRaisesRegex(ParseError, "empty_but_has_more"):
            fiverr.parse(json.dumps(data).encode(), fiverr.start_url())
        data["rawListingData"]["has_more"] = False
        page = fiverr.parse(json.dumps(data).encode(), fiverr.start_url())
        self.assertEqual(page.records, [])
        self.assertEqual(page.followups, [])


if __name__ == "__main__":
    unittest.main()
