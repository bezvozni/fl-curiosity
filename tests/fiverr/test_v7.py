"""Fiverr v7: kinds/ save real pages by Fiverr's ids, journals keep changes, replay is offline."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from urllib.parse import parse_qsl, urlsplit

from fl_curiosity.fiverr import parser, replay
from fl_curiosity.fiverr.urls import seller_reviews_url
from fl_curiosity.model import ParseError, Request
from fl_curiosity.fiverr.db.core import prepare, transaction
from fl_curiosity.fiverr.kinds import BY_KIND, kind_of
from fl_curiosity.fiverr.kinds.listing import listing_key
from fl_curiosity.tests.paths import REPO_ROOT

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


def queue(path, pages):
    """A catalogue queue database holding the given (url, task kind, fetched_at, body)."""
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE tasks(id INTEGER PRIMARY KEY, url TEXT, kind TEXT);"
        "CREATE TABLE responses(task_id INTEGER PRIMARY KEY, fetched_at REAL,"
        " status_code INTEGER, sha256 TEXT, body BLOB);"
    )
    for number, (url, kind, at, body, *status) in enumerate(pages, 1):
        db.execute("INSERT INTO tasks VALUES(?,?,?)", (number, url, kind))
        db.execute(
            "INSERT INTO responses VALUES(?,?,?,?,?)",
            (number, at, status[0] if status else 200, "", body),
        )
    db.commit()
    db.close()
    return path


class V7(unittest.TestCase):
    def setUp(self):
        folder = REPO_ROOT / "data" / "tmp" / "tests"
        folder.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=folder)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database = self.root / "fiverr-v7.sqlite"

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
        self.assertEqual("sitemap", kind_of("https://www.fiverr.com/sitemap_gigs.xml.gz").kind)
        self.assertIsNone(kind_of("https://www.fiverr.com/categories", "detail"))
        self.assertEqual("reviews", kind_of(seller_reviews_url(134083684), "detail").kind)

    def test_seller_reviews_are_read_page_after_page_and_saved_by_review_id(self):
        prepare(self.database)
        kind = BY_KIND["reviews"]
        first = seller_reviews_url(134083684)
        page = {
            "reviews": [
                {"id": "a1", "gig_id": 7, "username": "buyer", "value": 5, "comment": "Good"},
                {"id": "a2", "gig_id": 8, "username": "other", "score": 4, "star_rating_id": "s2"},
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
        self.assertEqual(result, {"reviews": 2, "without_gig": 1})
        self.assertEqual(
            [("a1", 7, 5.0), ("a2", 8, 4.0)],
            self.rows("SELECT review_id,gig_id,rating FROM reviews ORDER BY review_id"),
        )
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

    def test_gig_page_saves_by_gig_id_with_reviews_categories_and_media(self):
        prepare(self.database)
        data = BY_KIND["gig"].parse(GIG_BODY, GIG)
        with transaction(self.database) as db:
            result = BY_KIND["gig"].save(db, data, "2026-10-01T09:11:25+00:00")
        self.assertEqual(1, result["gig_snapshot"])
        (gig,) = self.rows("SELECT gig_id,seller_username,title,detail_observed_at FROM gigs")
        self.assertEqual(data["gig_id"], gig[0])
        self.assertEqual("user173", gig[1])
        self.assertEqual("2026-10-01T09:11:25+00:00", gig[3])
        self.assertEqual(result["reviews"], self.rows("SELECT count(*) FROM reviews")[0][0])
        self.assertGreater(result["media"], 0)
        self.assertTrue(self.rows("SELECT count(*) FROM categories")[0][0])
        self.assertEqual(1, self.rows("SELECT count(*) FROM seller_snapshots")[0][0])

    def test_same_page_again_adds_no_snapshot_changed_page_adds_one(self):
        prepare(self.database)
        kind = BY_KIND["gig"]
        data = kind.parse(GIG_BODY, GIG)
        with transaction(self.database) as db:
            kind.save(db, data, "2026-10-01T00:00:00+00:00")
            again = kind.save(db, data, "2026-10-02T00:00:00+00:00")
            changed = dict(data, title=data["title"] + " (new)")
            later = kind.save(db, changed, "2026-10-03T00:00:00+00:00")
        self.assertEqual(0, again["gig_snapshot"])
        self.assertEqual(1, later["gig_snapshot"])
        snapshots = self.rows(
            "SELECT observed_at,last_seen_at FROM gig_snapshots ORDER BY observed_at"
        )
        self.assertEqual(
            [
                ("2026-10-01T00:00:00+00:00", "2026-10-02T00:00:00+00:00"),
                ("2026-10-03T00:00:00+00:00", "2026-10-03T00:00:00+00:00"),
            ],
            snapshots,
        )
        self.assertTrue(self.rows("SELECT title FROM gigs")[0][0].endswith("(new)"))

    def test_listing_keeps_positions_and_ranks_per_filter_group(self):
        prepare(self.database)
        kind = BY_KIND["listing"]
        data = kind.parse(SEARCH_BODY, SEARCH)
        with transaction(self.database) as db:
            result = kind.save(db, data, "2026-09-30T13:13:10+00:00")
        self.assertEqual(len(data["cards"]), result["cards"])
        positions = self.rows("SELECT page,position,rank,gig_id FROM listing_positions")
        self.assertEqual(len(data["cards"]), len(positions))
        self.assertEqual((4, 1, 3 * 48 + 1), positions[0][:3])
        (listing,) = self.rows("SELECT listing_url,filters_json FROM listings")
        self.assertEqual([["query", "video editing"]], json.loads(listing[1]))
        self.assertEqual(
            len({card["gig_id"] for card in data["cards"]}),
            self.rows("SELECT count(*) FROM gigs WHERE detail_observed_at IS NULL")[0][0],
        )

    def test_replay_builds_v7_from_archive_without_network(self):
        archive = queue(
            self.root / "queue.sqlite",
            [
                (SEARCH, "listing", 1759237990, SEARCH_BODY),
                (CATEGORY, "listing", 1759237991, CATEGORY_BODY),
                (GIG, "detail", 1759309885, GIG_BODY),
                (SELLER, "detail", 1759309886, SELLER_BODY),
                (GIG, "detail", 1759309887, b"<html>no data</html>"),
                ("https://www.fiverr.com/unknown/x/y", "detail", 1759309888, b"{}"),
                (GIG, "detail", 1759309889, b"error page", 500),
            ],
        )
        with (
            patch("socket.socket", side_effect=AssertionError("network")),
            patch("fl_curiosity.fiverr.sdk.GatewayClient", side_effect=AssertionError),
        ):
            result = replay.project(archive, self.database)
        self.assertEqual({"listing": 2, "gig": 1, "seller": 1}, result["saved"])
        self.assertEqual({"gig": 1}, result["failed"])
        self.assertEqual(1, result["skipped"])
        self.assertEqual(GIG, result["errors"][0]["url"])
        self.assertEqual(2, self.rows("SELECT count(*) FROM listings")[0][0])
        self.assertEqual(1, self.rows("SELECT count(*) FROM gig_snapshots")[0][0])
        outcomes = dict(self.rows("SELECT outcome,count(*) FROM archive_pages GROUP BY outcome"))
        self.assertEqual({"saved": 4, "failed": 1, "skipped": 1}, outcomes)
        # A collector cycle later: only pages not yet in the database are parsed.
        self.assertEqual(0, replay.project(archive, self.database)["pages"])
        positions = self.rows("SELECT count(*) FROM listing_positions")[0][0]
        again = replay.project(archive, self.database, again=True)
        self.assertEqual(result["saved"], again["saved"])
        self.assertEqual(1, self.rows("SELECT count(*) FROM gig_snapshots")[0][0])
        self.assertEqual(positions, self.rows("SELECT count(*) FROM listing_positions")[0][0])

    def test_new_archived_pages_are_projected_incrementally(self):
        path = self.root / "queue.sqlite"
        queue(path, [(SEARCH, "listing", 1759237990, SEARCH_BODY)])
        self.assertEqual({"listing": 1}, replay.project(path, self.database)["saved"])
        db = sqlite3.connect(path)
        db.execute("INSERT INTO tasks VALUES(2,?,?)", (GIG, "detail"))
        db.execute("INSERT INTO responses VALUES(2,1759309885,200,'',?)", (GIG_BODY,))
        db.commit()
        db.close()
        result = replay.project(path, self.database)
        self.assertEqual(({"gig": 1}, 1), (result["saved"], result["pages"]))

    def test_other_database_versions_are_refused(self):
        other = self.root / "v6.sqlite"
        db = sqlite3.connect(other)
        db.execute("CREATE TABLE observations(x)")
        db.close()
        with self.assertRaisesRegex(ValueError, "not a Fiverr v7 database"):
            prepare(other)


if __name__ == "__main__":
    unittest.main()
