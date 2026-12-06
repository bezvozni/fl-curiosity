"""Sitemap families, compressed input and primary versus image loc semantics."""

import gzip
from pathlib import Path
import unittest

from fl_curiosity.gateway import Response
from unittest.mock import patch

from fl_curiosity.fiverr.sdk import FiverrDiscovery
from fl_curiosity.fiverr.kinds.sitemap import parse_sitemap as parse
from fl_curiosity.model import ParseError

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/fiverr/discovery"
GIG_MAP = "https://www.fiverr.com/sitemap_gigs1.xml.gz"
NS = "http://www.sitemaps.org/schemas/sitemap/0.9"


class Sitemaps(unittest.TestCase):
    def test_gzip_primary_loc_excludes_nested_image_loc(self):
        body = (
            f'<urlset xmlns="{NS}" xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">'
            "<url><loc>https://www.fiverr.com/editor/video</loc>"
            "<image:image><image:loc>https://cdn.example/image.jpg</image:loc></image:image>"
            "</url></urlset>"
        ).encode()
        result = parse(gzip.compress(body), GIG_MAP)
        self.assertEqual(["https://www.fiverr.com/editor/video"], [g.url for g in result.gigs])
        self.assertIsNone(result.gigs[0].id)
        self.assertEqual("not_applicable", result.pagination)

    def test_real_users_and_tags_indexes_do_not_fetch_children(self):
        for family in ("users", "tags"):
            body = (FIXTURES / (family + ".xml")).read_bytes()
            calls = []

            def fetch(url):
                calls.append(url)
                return Response(200, url, body)

            result = FiverrDiscovery(page=fetch).sitemap(
                f"https://www.fiverr.com/sitemap_{family}.xml.gz"
            )
            self.assertEqual(1, len(calls))
            self.assertEqual(2, len(result.followups))
            self.assertTrue(all(r.method == "sitemap" for r in result.followups))
            self.assertEqual((), result.gigs)

    def test_real_users_part_returns_seller_requests(self):
        result = parse(
            (FIXTURES / "users1.xml").read_bytes(), "https://www.fiverr.com/sitemap_users1.xml.gz"
        )
        self.assertEqual(2, len(result.followups))
        self.assertTrue(all(r.method == "seller" for r in result.followups))

    def test_real_tags_part_returns_search_requests(self):
        result = parse(
            (FIXTURES / "tags1.xml").read_bytes(), "https://www.fiverr.com/sitemap_tags1.xml.gz"
        )
        self.assertEqual(2, len(result.followups))
        self.assertTrue(all(r.method == "search" for r in result.followups))

    def test_tag_slug_keeps_published_plus_character(self):
        address = "https://www.fiverr.com/gigs/a+-content"
        body = f'<urlset xmlns="{NS}"><url><loc>{address}</loc></url></urlset>'.encode()
        result = parse(body, "https://www.fiverr.com/sitemap_tags1.xml.gz")
        self.assertEqual(address, result.followups[0].url)

    def test_foreign_index_and_cross_family_continuations_are_rejected(self):
        for loc in (
            "https://example.org/sitemap_gigs1.xml.gz",
            "https://www.fiverr.com/sitemap_users1.xml.gz",
        ):
            body = f'<sitemapindex xmlns="{NS}"><sitemap><loc>{loc}</loc></sitemap></sitemapindex>'.encode()
            with self.subTest(loc=loc), self.assertRaises(ParseError):
                parse(body, GIG_MAP)

    def test_html_or_unknown_xml_cannot_masquerade_as_empty_sitemap(self):
        for body in (b"<html/>", b"<urlset/>", b"not xml", b"\x1f\x8bwrong"):
            with self.subTest(body=body), self.assertRaises(ParseError):
                parse(body, GIG_MAP)

    def test_entity_declaration_and_compressed_expansion_are_bounded(self):
        body = b'<!DOCTYPE data [<!ENTITY test "value">]><urlset/>'
        with self.assertRaises(ParseError):
            parse(body, GIG_MAP)
        with patch("fl_curiosity.fiverr.kinds.sitemap.MAX_XML_BYTES", 128):
            with self.assertRaisesRegex(ParseError, "large_xml"):
                parse(gzip.compress(b" " * 512), GIG_MAP)

    def test_duplicate_entries_do_not_duplicate_output(self):
        entry = "<url><loc>https://www.fiverr.com/editor/video</loc></url>"
        result = parse(f'<urlset xmlns="{NS}">{entry}{entry}</urlset>'.encode(), GIG_MAP)
        self.assertEqual(1, len(result.gigs))

    def test_known_empty_xml_is_valid_but_not_whole_site_complete(self):
        result = parse(f'<urlset xmlns="{NS}"/>'.encode(), GIG_MAP)
        self.assertEqual((), result.gigs)
        self.assertTrue(result.limitations)
        self.assertNotIn("complete", result.to_dict())

    def test_utf16_cannot_bypass_entity_guard_plain_or_gzipped(self):
        text = (
            '<?xml version="1.0" encoding="UTF-16"?>'
            '<!DOCTYPE urlset [<!ENTITY gig "https://www.fiverr.com/editor/video">]>'
            f'<urlset xmlns="{NS}"><url><loc>&gig;</loc></url></urlset>'
        )
        for body in (text.encode("utf-16"), gzip.compress(text.encode("utf-16"))):
            with self.subTest(gzipped=body.startswith(b"\x1f\x8b")), self.assertRaises(ParseError):
                parse(body, GIG_MAP)


if __name__ == "__main__":
    unittest.main()
