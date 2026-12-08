"""Fiverr database: kinds/ save real pages by Fiverr's ids; versions only when changed."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from urllib.parse import parse_qsl, urlsplit

from fl_curiosity.fiverr import parser
from fl_curiosity.fiverr.urls import seller_reviews_url
from fl_curiosity.model import ParseError, Request
from fl_curiosity.fiverr.db.core import prepare
from fl_curiosity.results import transaction
from fl_curiosity.fiverr.kinds import BY_KIND, kind_of
from fl_curiosity.fiverr.kinds.listing import listing_key
from fl_curiosity.tests.paths import REPO_ROOT

AT = "2026-12-01T10:00:00Z"  # a review's created_at

FIXTURES = REPO_ROOT / "tests" / "fixtures" / "fiverr"
GIG = "https://www.fiverr.com/user173/do-professional-video-editing-or-whatever-you-want"
GIG_BODY = (
    FIXTURES / "gig-audits" / "20261001T091125Z-video-editor" / "response.sanitized.html"
).read_bytes()
SEARCH = "https://www.fiverr.com/search/gigs?query=video+editing&page=4"
SEARCH_BODY = (
    FIXTURES / "scraperapi-probes" / "20260930T131310Z" / "response.sanitized.html"
).read_bytes()
CATEGORY = "https://www.fiverr.com/categories/programming-tech/website-development?page=1"
CATEGORY_BODY = (FIXTURES / "discovery" / "category.json").read_bytes()
SELLER = "https://www.fiverr.com/user134"
SELLER_BODY = (FIXTURES / "discovery" / "seller.json").read_bytes()


class Database(unittest.TestCase):
    def setUp(self):
        folder = REPO_ROOT / "data" / "tmp" / "tests"
        folder.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=folder)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database = self.root / "fiverr.sqlite"

    def rows(self, sql, *args):
        db = sqlite3.connect(self.database)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def test_urls_choose_their_kind(self):
        self.assertEqual("gig", kind_of(GIG, "detail").kind)
        self.assertEqual("listing", kind_of(SEARCH, "listing").kind)
        self.assertEqual("listing", kind_of(CATEGORY).kind)
        self.assertEqual("seller", kind_of(SELLER).kind)
        self.assertEqual("directory", kind_of("https://www.fiverr.com/categories").kind)
        self.assertEqual(
            "portfolio",
            kind_of("https://www.fiverr.com/portfolio/api/sellers/editor/portfolio").kind,
        )
        self.assertIsNone(kind_of("https://www.fiverr.com/categories", "detail"))
        self.assertEqual("reviews", kind_of(seller_reviews_url(134083684), "detail").kind)

    def test_seller_reviews_are_read_page_after_page_and_saved_by_review_id(self):
        prepare(self.database)
        kind = BY_KIND["reviews"]
        first = seller_reviews_url(134083684)
        page = {
            "reviews": [
                {
                    "id": "a1",
                    "gig_id": 7,
                    "username": "buyer",
                    "value": 5,
                    "comment": "Good",
                    "created_at": AT,
                },
                {
                    "id": "a2",
                    "gig_id": 8,
                    "username": "other",
                    "score": 4,
                    "star_rating_id": "s2",
                    "created_at": AT,
                },
                {"id": "a3", "username": "no-gig", "value": 3},
            ],
            "has_next": True,
            "total_count": 120,
        }
        data = kind.parse(json.dumps(page).encode(), first)
        self.assertEqual(data["user_id"], 134083684)
        (following,) = kind.leads_to(data)
        query = dict(parse_qsl(urlsplit(following).query))
        self.assertEqual(query["last_review_id"], "a3")
        self.assertEqual(query["user_id"], "134083684")
        self.assertEqual("reviews", kind_of(following, "detail").kind)
        with transaction(self.database) as db:
            result = kind.save(db, data, "2026-12-05T00:00:00+00:00")
        self.assertEqual(result["versions"], 2)  # the review without a gig is not saved
        self.assertEqual(
            [("a1", 7, 5.0), ("a2", 8, 4.0)],
            self.rows("SELECT review_id, gig_id, rating FROM review_current ORDER BY review_id"),
        )
        # The reviewed gigs are known by id before their own pages are read.
        self.assertEqual([(7,), (8,)], self.rows("SELECT gig_id FROM gig ORDER BY gig_id"))
        last = kind.parse(
            json.dumps({"reviews": {"reviews": [], "has_next": False}}).encode(), following
        )
        self.assertEqual(kind.leads_to(last), [])
        for body in (b"<html>challenge</html>", b'{"reviews": "none"}', b'{"reviews": []}'):
            with self.subTest(body=body), self.assertRaises(ParseError):
                kind.parse(body, first)

    def test_live_parser_follows_gig_to_seller_and_seller_to_all_reviews(self):
        gig = parser.parse(GIG_BODY, GIG, "detail")
        self.assertIn(Request("https://www.fiverr.com/user173", "detail"), gig.followups)
        profile = parser.parse(SELLER_BODY, SELLER, "detail")
        (seller,) = profile.records
        self.assertEqual(seller.kind, "seller")
        reviews = [item for item in profile.followups if "/seller_page/api/reviews" in item.url]
        self.assertEqual(reviews, [Request(seller_reviews_url(int(seller.id)), "detail")])
        self.assertTrue(all(item.kind == "detail" for item in profile.followups))

    def test_listing_key_keeps_filters_and_drops_page(self):
        first = listing_key(CATEGORY.replace("page=1", "page=3") + "&seller_language=uk&filter=new")
        second = listing_key(CATEGORY + "&filter=new&seller_language=uk")
        self.assertEqual(first, second)
        self.assertNotEqual(first[0], listing_key(CATEGORY + "&filter=rating")[0])
        self.assertNotIn("page=", first[0])

    def agency_page(self, username, slug):
        """The profile of an agency owner as Fiverr serves it at /agencies/<slug> (07.12.2026):
        the gigs are in "gigs", there is no gigsData. Shape from a live incident (user999)."""
        props = {
            "username": username,
            "agency": {"slug": slug},
            "seller": {
                "user": {"id": "87659224", "name": username, "profile": {"displayName": "Shop"}},
                "approvedGigsCount": 1,
            },
            "gigs": [
                {
                    "gig_id": 264505893,
                    "title": "be your shopify virtual assistant",
                    "seller_name": username,
                    "gig_url": f"/{username}/be-your-shopify-virtual-assistant",
                }
            ],
        }
        return (
            f'<html><head><link rel="canonical" href="https://www.fiverr.com/agencies/{slug}">'
            '</head><body><script id="perseus-initial-props" type="application/json">'
            + json.dumps(props)
            + "</script></body></html>"
        ).encode()

    def test_agency_owner_profile_is_the_requested_seller(self):
        kind = BY_KIND["seller"]
        data = kind.parse(
            self.agency_page("user999", "ecomdreamz"),
            SELLER.replace("user134", "user999"),
        )
        self.assertEqual("user999", data["username"])
        self.assertEqual(["264505893"], [gig["gig_id"] for gig in data["gigs"]])
        # Another seller's agency page is still refused.
        with self.assertRaises(ParseError):
            kind.parse(
                self.agency_page("someoneelse", "ecomdreamz"),
                SELLER.replace("user134", "user999"),
            )

    def test_null_attribute_options_are_skipped(self):
        # Fiverr left null options in metadataAttributes (07.12.2026, two live gigs).
        from fl_curiosity.fiverr.kinds.gig import page_fields

        payload = {
            "description": {
                "metadataAttributes": [
                    {"name": "industry", "options": [{"value": "business"}, None]},
                    None,
                ]
            }
        }
        self.assertEqual(["business"], [a["value"] for a in page_fields(payload)["attributes"]])

    def test_gig_page_saves_by_gig_id_with_categories_and_media(self):
        prepare(self.database)
        data = BY_KIND["gig"].parse(GIG_BODY, GIG)
        with transaction(self.database) as db:
            BY_KIND["gig"].save(db, data, "2026-10-01T09:11:25+00:00")
        (gig,) = self.rows("SELECT gig_id, seller_username, version_at, rating FROM gig_current")
        self.assertEqual((data["gig_id"], "user173"), gig[:2])
        self.assertEqual("2026-10-01T09:11:25+00:00", gig[2])
        self.assertEqual(5, gig[3])
        # Reviews come only from the seller reviews API (one source, no flipping versions).
        self.assertGreater(len(data["reviews"]), 0)
        self.assertEqual(0, self.rows("SELECT count(*) FROM review")[0][0])
        self.assertGreater(self.rows("SELECT count(*) FROM gig_media")[0][0], 0)
        self.assertGreater(self.rows("SELECT count(*) FROM gig_package")[0][0], 0)
        self.assertGreater(self.rows("SELECT count(*) FROM gig_tag")[0][0], 0)
        self.assertEqual(
            [("Video & Animation",)],
            self.rows("SELECT name FROM category WHERE category_id=20"),
        )
        # Levels are separate tables: subcategory ids repeat category ids.
        (subcategory,) = self.rows(
            "SELECT s.category_id FROM gig_current g "
            "JOIN subcategory s ON s.subcategory_id=g.subcategory_id"
        )
        self.assertEqual((20,), subcategory)
        # The seller is known by name; its data comes from its own profile page.
        self.assertEqual(
            [("user173", None)], self.rows("SELECT username, version_id FROM seller_current")
        )

    def test_same_page_again_adds_no_version_changed_page_adds_one(self):
        prepare(self.database)
        kind = BY_KIND["gig"]
        data = kind.parse(GIG_BODY, GIG)
        with transaction(self.database) as db:
            kind.save(db, data, "2026-10-01T00:00:00+00:00")
            again = kind.save(db, data, "2026-10-02T00:00:00+00:00")
            changed = dict(data, title=data["title"] + " (new)")
            later = kind.save(db, changed, "2026-10-03T00:00:00+00:00")
        self.assertEqual(0, again["versions"])
        self.assertEqual(1, later["versions"])
        versions = self.rows(
            "SELECT observed_at,last_seen_at FROM gig_version ORDER BY observed_at"
        )
        self.assertEqual(
            [
                ("2026-10-01T00:00:00+00:00", "2026-10-02T00:00:00+00:00"),
                ("2026-10-03T00:00:00+00:00", "2026-10-03T00:00:00+00:00"),
            ],
            versions,
        )
        # One row per gig with its latest version, by the site's id.
        (latest,) = self.rows("SELECT gig_id, title FROM gig_current")
        self.assertTrue(latest[1].endswith("(new)"))

    def test_listing_page_is_versioned_only_when_order_or_count_changes(self):
        prepare(self.database)
        kind = BY_KIND["listing"]
        data = kind.parse(SEARCH_BODY, SEARCH)
        with transaction(self.database) as db:
            kind.save(db, data, "2026-09-30T13:13:10+00:00")
            again = kind.save(db, data, "2026-09-30T14:00:00+00:00")
            moved = dict(data, cards=list(reversed(data["cards"])))
            later = kind.save(db, moved, "2026-09-30T15:00:00+00:00")
        self.assertEqual((0, 1), (again["versions"], later["versions"]))
        (page,) = self.rows("SELECT page_url, version_id, page_size FROM listing_page_current")
        self.assertTrue(page[0].endswith("page=4"))
        self.assertIn("query=video+editing", page[0])
        ranked = self.rows(
            "SELECT gig_id FROM listing_page_gig WHERE version_id=? ORDER BY position", page[1]
        )
        self.assertEqual([card["gig_id"] for card in moved["cards"]], [r[0] for r in ranked])
        self.assertEqual(48, page[2])
        # Cards only name their gigs: one row each, no version until the gig page.
        self.assertEqual(
            len({card["gig_id"] for card in data["cards"]}),
            self.rows("SELECT count(*) FROM gig WHERE current_version_id IS NULL")[0][0],
        )

    def test_empty_filter_result_keeps_the_site_count_zero(self):
        prepare(self.database)
        kind = BY_KIND["listing"]
        url = CATEGORY.replace("?page=1", "?page=1&ref=seller_location:BY")
        body = {
            "listingAttributes": {"page": 1},
            "rawListingData": {"has_more": False, "num_found": 0},
            "listings": [{"gigs": []}],
        }
        data = kind.parse(json.dumps(body).encode(), url)
        self.assertEqual(([], 0), (data["cards"], data["reported_total"]))
        with transaction(self.database) as db:
            kind.save(db, data, "2026-12-07T00:40:00+00:00")
        self.assertEqual(
            [(0, 0, 0)],
            self.rows(
                "SELECT (SELECT count(*) FROM listing_page_gig g WHERE g.version_id=p.version_id),"
                " reported_total, has_more FROM listing_page_current p"
            ),
        )
        del body["rawListingData"]["num_found"]
        self.assertIsNone(kind.parse(json.dumps(body).encode(), url)["reported_total"])

    def test_other_database_versions_are_refused(self):
        other = self.root / "v6.sqlite"
        db = sqlite3.connect(other)
        db.execute("CREATE TABLE observations(x)")
        db.close()
        with self.assertRaisesRegex(ValueError, "not a layout 8 result database"):
            prepare(other)


if __name__ == "__main__":
    unittest.main()
