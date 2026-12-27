"""Fiverr collector on one database: queue, refresh, retries and incidents, offline."""

import gzip
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from collector import workers as shared
from fiverr import collect, fetch
from fiverr.kinds import BY_KIND
from collector.storage import transaction
from collector.storage.queue import queue_take
from fiverr.kinds import directory
from fiverr.urls import seller_reviews_url
from collector.storage import IN_WORK, RETRY_PAUSES
from tests.paths import REPO_ROOT
from collector.gateway import GatewayBusy, HTTPFailure, Response

AT = "2026-12-01T10:00:00Z"  # a review's created_at

FIXTURES = REPO_ROOT / "tests" / "fixtures"
CATEGORY = "https://www.fiverr.com/categories/programming-tech/website-development?page=1"
GIG = "https://www.fiverr.com/user173/do-professional-video-editing-or-whatever-you-want"
SELLER = "https://www.fiverr.com/user134"
PAGES = {
    CATEGORY: (FIXTURES / "fiverr" / "discovery" / "category.json").read_bytes(),
    GIG: (
        FIXTURES
        / "fiverr"
        / "gig-audits"
        / "20261001T091125Z-video-editor"
        / "response.sanitized.html"
    ).read_bytes(),
    SELLER: (FIXTURES / "fiverr" / "discovery" / "seller.json").read_bytes(),
}
DIRECTORY_BODY = (FIXTURES / "core" / "fiverr-directory-20261121.html").read_bytes()


class Site:
    """A fake Fiverr adapter: known pages answer 200, anything else 404."""

    def __init__(self, pages, error=None):
        self.pages = pages
        self.error = error
        self.requests = []

    def get(self, url):
        self.requests.append(url)
        if self.error is not None:
            raise self.error
        if url in self.pages:
            return Response(200, url, self.pages[url], {"content-type": "text/html"})
        raise HTTPFailure("HTTP 404", body=b"gone", status_code=404)


class _Adapter:
    def __init__(self, get):
        self.get = get
        self.requests = []


class Database(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.database = self.root / "fiverr.sqlite"
        shared.start(collect.site(), self.database)
        self.db = sqlite3.connect(self.database)
        # The directory is not part of these runs: the listing below stands for it.
        self.db.execute("UPDATE queue SET status='done',ready_at=? ", (time.time() + 1e6,))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.folder.cleanup()

    def queue(self, *urls):
        with transaction(self.database) as db:
            shared.add(collect.site(), db, urls, time.time())

    def run_site(self, site, workers=1, **options):
        collector = shared.Collector(
            collect.site(page=site.get), self.database, self.root / "state", workers=workers
        )
        return collector.run(until_idle=True, **options)

    def row(self, url):
        return self.db.execute(
            "SELECT status,attempts,ready_at,error FROM queue WHERE url=?", (url,)
        ).fetchone()


class CollectTest(Database):
    def test_listing_gig_and_seller_are_saved_and_followed(self):
        self.queue(CATEGORY, GIG, SELLER)
        site = Site(PAGES)
        result = self.run_site(site, workers=2)
        for url in PAGES:
            self.assertEqual("done", self.row(url)[0], url)
        self.assertGreater(self.db.execute("SELECT count(*) FROM gig").fetchone()[0], 10)
        self.assertGreater(self.db.execute("SELECT count(*) FROM listing_page").fetchone()[0], 0)
        self.assertEqual(
            1,
            self.db.execute(
                "SELECT count(*) FROM gig WHERE current_version_id IS NOT NULL"
            ).fetchone()[0],
        )
        # Pages the listing and the gig lead to were queued; the fake site has none of them,
        # so each 404 ends its page for good and leaves an incident.
        kinds = dict(self.db.execute("SELECT kind,count(*) FROM queue GROUP BY kind"))
        self.assertGreater(kinds["gig"], 10)
        self.assertIn("listing", kinds)
        # A 404 is 'gone' (removed on the site), not 'failed'.
        gone = self.db.execute("SELECT count(*) FROM queue WHERE status='gone'").fetchone()
        self.assertEqual(gone[0], result["failed"])
        # Only the gig's media files wait: this run has no media workers.
        pending = self.db.execute(
            "SELECT DISTINCT kind FROM queue WHERE status='pending'"
        ).fetchall()
        self.assertEqual([("media",)], pending)
        incidents = list((self.root / "state" / "incidents").glob("*.json"))
        self.assertEqual(result["failed"], len(incidents))
        record = json.loads(incidents[0].read_text(encoding="utf-8"))
        self.assertEqual(404, record["http_status"])
        self.assertTrue((incidents[0].parent / record["body_file"]).is_file())

    def test_reviews_are_a_feed_read_until_a_known_review(self):
        # Issue #141: a later page's URL names the review it follows; it is read once, and the
        # walk stops at the first known review, so a new review does not re-walk the seller.
        def page(ids, more):
            reviews = [
                {
                    "id": i,
                    "gig_id": 7,
                    "username": "b",
                    "value": 5,
                    "comment": "ok",
                    "created_at": AT,
                }
                for i in ids
            ]
            return json.dumps({"reviews": reviews, "has_next": more}).encode()

        first = seller_reviews_url(45980)
        second = seller_reviews_url(45980, {"id": "r2"})
        self.queue(first)
        self.run_site(Site({first: page(["r1", "r2"], True), second: page(["r3"], False)}))
        self.assertEqual(("done", 3), (self.row(second)[0], self.count("review")))
        self.assertGreater(self.row(first)[2], time.time() + collect.REFRESH["reviews"] - 60)
        self.assertGreater(self.row(second)[2], time.time() + 50 * 365 * 86400)
        # A week later one new review: the first page now ends at the known r1, so its next
        # page (a new cursor URL) is not queued.
        self.db.execute("UPDATE queue SET ready_at=0 WHERE url=?", (first,))
        self.db.commit()
        shifted = seller_reviews_url(45980, {"id": "r1"})
        site = Site({first: page(["r0", "r1"], True)})
        self.run_site(site)
        self.assertEqual([first], site.requests)
        self.assertIsNone(self.row(shifted))
        self.assertEqual(4, self.count("review"))

    def test_a_new_page_goes_before_overdue_refreshes_of_its_kind(self):
        # Issue #141: a page never collected waits behind no refresh of the same kind.
        old = "https://www.fiverr.com/someone/old-gig"
        self.queue(old, GIG)
        self.db.execute("UPDATE queue SET status='done',done_at='x',ready_at=1 WHERE url=?", (old,))
        self.db.commit()
        taken = queue_take(self.database, time.time(), ("gig",))
        self.assertEqual(GIG, taken["url"])
        self.assertEqual(old, queue_take(self.database, time.time(), ("gig",))["url"])

    def test_a_portfolio_404_is_a_seller_without_a_portfolio(self):
        # Issue #143: the portfolio API's 404 is the fact "no portfolio", saved as data;
        # no incident, no retry.
        url = "https://www.fiverr.com/portfolio/api/sellers/user134/portfolio"
        self.queue(url)
        with patch.object(fetch, "fetch", side_effect=HTTPFailure("HTTP 404", status_code=404)):
            self.run_site(_Adapter(fetch.get))
        self.assertEqual("done", self.row(url)[0])
        self.assertEqual(
            [("user134", 0, 0)],
            self.db.execute(
                "SELECT username, has_portfolio, projects FROM seller_portfolio"
            ).fetchall(),
        )
        self.assertFalse((self.root / "state" / "incidents").exists())
        # A real portfolio index notes the seller's projects.
        sample = json.loads(
            (FIXTURES / "fiverr/samples/portfolio-cosmetics.json").read_text(encoding="utf-8")
        )
        data = BY_KIND["portfolio"].parse(
            gzip.decompress((FIXTURES / sample["body"]).read_bytes()), sample["url"]
        )
        with transaction(self.database) as db:
            first = dict(BY_KIND["portfolio"].save(db, data, "2026-12-07T15:00:00+00:00"))
        # The table keeps no history: a read that changes nothing is not counted as a change.
        with transaction(self.database) as db:
            again = dict(BY_KIND["portfolio"].save(db, data, "2026-12-07T16:00:00+00:00"))
        self.assertEqual((2, 0), (first["versions"], again["versions"]))
        self.assertEqual(
            (1, 17),
            self.db.execute(
                "SELECT has_portfolio, projects FROM seller_portfolio WHERE username='user053'"
            ).fetchone(),
        )

    def test_a_category_queues_only_filters_with_gigs_and_keeps_the_counts(self):
        # A filtered listing the site answers empty is a wasted request.
        kind = BY_KIND["category"]
        url = "https://www.fiverr.com/categories/video-animation/video-editing"
        body = gzip.decompress(
            (FIXTURES / "fiverr" / "category-vertical-video-20261002.html.gz").read_bytes()
        )
        data = kind.parse(body, url)
        self.assertEqual(10, len(kind.leads_to(data)))
        data["counts"] = [
            row
            for row in data["counts"]
            if (row["facet"], row["value"])
            not in (("seller_location", "BY"), ("seller_language", "uk"), ("seller_language", "UK"))
        ]
        leads = kind.leads_to(data)
        self.assertEqual(6, len(leads))
        self.assertFalse(any("BY" in lead or "%3Auk" in lead for lead in leads))
        with transaction(self.database) as db:
            kind.save(db, data, "2026-12-07T15:00:00+00:00")
        self.assertEqual(
            (680,),
            self.db.execute(
                "SELECT f.gigs FROM category_page_current c JOIN category_page_facet f"
                " ON f.version_id=c.version_id WHERE f.facet='seller_location' AND f.value='UA'"
            ).fetchone(),
        )
        # A facet the page does not list: its filters are all requested, the other one's by counts.
        self.assertEqual(10, len(kind.leads_to(dict(data, facets=[]))))
        leads = kind.leads_to(dict(data, facets=["seller_location"]))
        self.assertEqual(8, len(leads))
        self.assertFalse(any("BY" in lead for lead in leads))

    def test_a_category_page_without_counts_queues_every_filter(self):
        kind = BY_KIND["category"]
        url = "https://www.fiverr.com/categories/video-animation/video-editing"
        cases = (
            ("", 10),
            ('"facets": null,', 10),
            # An empty list on a category with gigs is not a zero.
            ('"facets": {"seller_language": [], "seller_location": []},', 10),
            # An unreadable value makes its whole facet unknown.
            (
                '"facets": {"seller_language": [{"id": "en", "count": 9}],'
                ' "seller_location": [{"id": "UA", "count": "3"}]},',
                6,
            ),
        )
        for facets, expected in cases:
            body = (
                '<script id="perseus-initial-props">{'
                + facets
                + '"rawListingData": {"num_found": 5}}</script>'
            ).encode()
            data = kind.parse(body, url)
            self.assertFalse(kind.complete(data))
            self.assertEqual(expected, len(kind.leads_to(data)), facets)
        # A category with no gigs at all: an empty list is a real zero.
        body = (
            '<script id="perseus-initial-props">{"facets": {"seller_language": [],'
            ' "seller_location": []}, "rawListingData": {"num_found": 0}}</script>'
        ).encode()
        data = kind.parse(body, url)
        self.assertTrue(kind.complete(data))
        self.assertEqual([], kind.leads_to(data))

    def test_a_filter_that_lost_its_gigs_waits_for_the_next_count(self):
        url = "https://www.fiverr.com/categories/video-animation/video-editing"
        body = gzip.decompress(
            (FIXTURES / "fiverr" / "category-vertical-video-20261002.html.gz").read_bytes()
        )
        first = [lead for lead in directory.filtered(url) if "BY" in lead]
        later_pages = [lead.replace("page=1", "page=" + n) for lead in first for n in ("2", "12")]
        self.queue(*directory.filtered(url), *later_pages)
        self.db.execute("UPDATE queue SET status='done' WHERE url=?", (later_pages[0],))
        self.db.commit()
        self.queue(url)
        no_belarus = body.replace(b'"id": "BY", "count": 38', b'"id": "BY", "count": 0')
        self.assertNotEqual(body, no_belarus)
        self.run_site(Site({url: no_belarus}), max_requests=1)
        later = time.time() + collect.REFRESH["category"]
        for listing in directory.filtered(url) + later_pages:
            ready_at = self.row(listing)[2]
            if "BY" in listing:
                self.assertGreater(ready_at, later, listing)
            else:
                self.assertLess(ready_at, later, listing)
        # The next count has Belarus gigs again: the filter is read before its rest is over.
        self.db.execute("UPDATE queue SET ready_at=0 WHERE url=?", (url,))
        self.db.commit()
        self.run_site(Site({url: body}), max_requests=1)
        self.assertTrue(all(self.row(lead)[2] < later for lead in first))

    def test_a_category_page_given_up_still_queues_its_filters(self):
        url = "https://www.fiverr.com/categories/video-animation/video-editing"
        self.queue(url)
        for _ in range(len(RETRY_PAUSES) + 1):
            self.db.execute("UPDATE queue SET ready_at=0 WHERE url=?", (url,))
            self.db.commit()
            self.run_site(Site({url: b"<html>no data</html>"}), max_requests=1)
        self.assertEqual("failed", self.row(url)[0])
        queued = {
            row[0]
            for row in self.db.execute("SELECT url FROM queue WHERE kind='listing'").fetchall()
        }
        self.assertEqual(set(directory.filtered(url)), queued)

    def count(self, table):
        return self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]

    def test_details_go_before_listings(self):
        self.queue(CATEGORY, GIG)
        site = Site(PAGES)
        self.run_site(site, max_requests=1)
        self.assertEqual([GIG], site.requests)

    def test_done_page_waits_for_refresh_and_is_not_reset_by_a_new_link(self):
        self.queue(GIG)
        self.run_site(Site({GIG: PAGES[GIG]}))
        status, _, ready_at, _ = self.row(GIG)
        self.assertEqual("done", status)
        self.assertGreater(ready_at, time.time() + collect.REFRESH["gig"] - 60)
        self.queue(GIG)
        site = Site({GIG: PAGES[GIG]})
        self.run_site(site)
        self.assertNotIn(GIG, site.requests)
        self.db.execute("UPDATE queue SET ready_at=0 WHERE url=?", (GIG,))
        self.db.commit()
        site = Site({GIG: PAGES[GIG]})
        self.run_site(site)
        self.assertEqual([GIG], site.requests[:1])

    def test_failure_waits_its_pause_and_is_kept_for_debugging(self):
        self.queue(GIG)
        site = Site({}, HTTPFailure("HTTP 503", body=b"<html>busy</html>", status_code=503))
        result = self.run_site(site)
        status, attempts, ready_at, error = self.row(GIG)
        self.assertEqual(("pending", 1, "HTTP 503"), (status, attempts, error))
        self.assertGreater(ready_at, time.time() + RETRY_PAUSES[0] - 5)
        self.assertEqual(1, result["failed"])
        record = next((self.root / "state" / "incidents").glob("*.json"))
        self.assertEqual(GIG, json.loads(record.read_text(encoding="utf-8"))["url"])

    def test_parse_error_is_a_failure_with_the_page_kept(self):
        self.queue(GIG)
        self.run_site(Site({GIG: b"<html>not a gig</html>"}))
        status, attempts, _, error = self.row(GIG)
        self.assertEqual(("pending", 1), (status, attempts))
        self.assertTrue(error)
        record = json.loads(
            next((self.root / "state" / "incidents").glob("*.json")).read_text(encoding="utf-8")
        )
        self.assertIsNotNone(record["body_file"])

    def test_an_unexpected_page_is_retried_then_given_up_with_both_urls(self):
        # A gig that now opens its category page (observed 07.12.2026): no special case, the
        # one rule retries it after every pause, then gives it up; collection goes on.
        moved = "https://www.fiverr.com/categories/business/business-tips"
        body = (
            f'<link rel="canonical" href="{moved}">'
            '<script id="perseus-initial-props">{}</script>'
        ).encode()

        class Moved(Site):
            def get(self, url):
                response = super().get(url)
                response.url = moved
                return response

        self.queue(GIG)
        for attempt in range(1, len(RETRY_PAUSES) + 2):
            self.db.execute("UPDATE queue SET ready_at=0 WHERE url=?", (GIG,))
            self.db.commit()
            self.run_site(Moved({GIG: body}))
            status, attempts, _, _ = self.row(GIG)
            self.assertEqual(attempt, attempts)
            self.assertEqual("failed" if attempt > len(RETRY_PAUSES) else "pending", status)
        records = [
            json.loads(path.read_text(encoding="utf-8"))
            for path in sorted((self.root / "state" / "incidents").glob("*.json"))
        ]
        self.assertEqual(len(RETRY_PAUSES) + 1, len(records))
        self.assertEqual((GIG, moved), (records[-1]["url"], records[-1]["effective_url"]))
        self.assertEqual([False] * len(RETRY_PAUSES) + [True], [r["given_up"] for r in records])

    def test_busy_gateway_spends_no_attempt(self):
        self.queue(GIG)
        self.run_site(Site({}, GatewayBusy("rate_limited", 0)), max_requests=1)
        status, attempts, _, _ = self.row(GIG)
        self.assertEqual(("pending", 0), (status, attempts))

    def test_a_refused_page_waits_a_minute_not_the_whole_pause_of_its_worker(self):
        self.queue(GIG)
        self.run_site(Site({}, GatewayBusy("capsolver_task_rejected", 300)), max_requests=1)
        self.assertIsNotNone(queue_take(self.database, time.time() + 60, collect.ORDER))

    def test_a_taken_page_returns_by_itself_when_its_worker_never_finished(self):
        self.queue(GIG)
        now = time.time()
        task = queue_take(self.database, now, collect.ORDER)
        self.assertEqual(GIG, task["url"])
        self.assertIsNone(queue_take(self.database, now + 1, collect.ORDER))
        self.assertEqual(GIG, queue_take(self.database, now + IN_WORK + 1, collect.ORDER)["url"])

    def test_gig_links_are_queued_without_their_query(self):
        self.queue(GIG + "?context_referrer=listing&pos=3")
        self.assertEqual("pending", self.row(GIG)[0])


class CDN:
    """A fake CDN answering byte ranges of one file per URL."""

    def __init__(self, files, content_type="video/mp4"):
        self.files = files
        self.content_type = content_type
        self.requests = []

    def get(self, url, headers):
        self.requests.append((url, headers))
        data = self.files[url]
        start, end = (int(x) for x in headers["Range"][6:].split("-"))
        end = min(end, len(data) - 1)
        headers = {
            "Content-Type": self.content_type,
            "Content-Range": f"bytes {start}-{end}/{len(data)}",
        }
        return Response(206, url, data[start : end + 1], headers)

    def media(self, url):
        return fetch.media(url, get=self.get)


class MediaTest(Database):
    def test_one_variant_per_item_and_no_avatars(self):
        data = BY_KIND["gig"].parse(PAGES[GIG], GIG)
        urls = collect.media_wanted("gig", data)
        slides = {
            ref["source_path"].split(".slide.")[0]
            for ref in data["media_references"]
            if ".slide." in ref["source_path"]
        }
        # One file per gallery slide and the seller's intro video; no portfolio previews.
        self.assertEqual(len(slides) + 1, len(urls))
        video = [
            ref["url"]
            for ref in data["media_references"]
            if ref["source_path"] == "gallery.slides[0].slide.videoSrc"
        ]
        self.assertIn(video[0], urls)
        self.assertEqual(
            [],
            collect.media_wanted(
                "gig",
                {
                    "media_references": [
                        {
                            "url": "https://fiverr-res.cloudinary.com/a.jpg",
                            "source_path": "x",
                            "scope": "seller_avatar",
                        },
                        {
                            "url": "https://example.com/a.jpg",
                            "source_path": "y",
                            "scope": "gig_gallery",
                        },
                    ]
                },
            ),
        )

    def test_file_is_downloaded_in_ranges_once(self):
        url = "https://fiverr-res.cloudinary.com/video/upload/v1/a.mp4"
        data = bytes(range(256)) * 50000  # 12.8 MB: two ranges
        with transaction(self.database) as db:
            shared.add(collect.site(), db, [url], time.time(), kind="media")
        cdn = CDN({url: data})
        collector = shared.Collector(
            collect.site(page=Site({}).get, media=cdn.media),
            self.database,
            self.root / "state",
            workers=1,
            media_workers=1,
        )
        result = collector.run(until_idle=True)
        self.assertEqual(1, result["media"])
        self.assertEqual(2, len(cdn.requests))
        row = self.db.execute("SELECT sha256,path,bytes,content_type FROM files").fetchone()
        self.assertEqual(len(data), row[2])
        self.assertEqual("video/mp4", row[3])
        self.assertEqual(data, (self.root / "state" / "files" / row[1]).read_bytes())
        self.assertEqual("done", self.row(url)[0])

    def test_html_instead_of_media_is_a_failure(self):
        url = "https://fiverr-res.cloudinary.com/images/a.jpg"
        with transaction(self.database) as db:
            shared.add(collect.site(), db, [url], time.time(), kind="media")
        cdn = CDN({url: b"<html>denied</html>"}, content_type="text/html")
        collector = shared.Collector(
            collect.site(page=Site({}).get, media=cdn.media),
            self.database,
            self.root / "state",
            workers=1,
            media_workers=1,
        )
        collector.run(until_idle=True)
        status, attempts, _, error = self.row(url)
        self.assertEqual(("pending", 1), (status, attempts))
        self.assertIn("page_instead_of_file", error)


class DirectoryTest(unittest.TestCase):
    def test_directory_leads_to_every_category_page(self):
        # Each category's own page; it queues the filtered listings that have gigs.
        data = directory.parse(DIRECTORY_BODY, collect.DIRECTORY)
        categories = {
            url.split("?")[0]
            for url in data["listings"]
            if len(url.split("?")[0].split("/")) >= 6  # https: '' host categories a b
        }
        urls = directory.leads_to(data)
        self.assertEqual(sorted(categories), sorted(urls))
        self.assertIn("https://www.fiverr.com/categories/graphics-design/game-art", urls)
        self.assertTrue(all(BY_KIND["category"].matches(url) for url in urls))


if __name__ == "__main__":
    unittest.main()
