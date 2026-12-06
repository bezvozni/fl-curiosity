"""Fiverr collector on one v7 database: queue, refresh, retries and incidents, offline."""

import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from fl_curiosity.fiverr import collect
from fl_curiosity.fiverr.kinds import directory
from fl_curiosity.store import RETRY_PAUSES
from fl_curiosity.tests.paths import REPO_ROOT
from fl_curiosity.transport import HTTPFailure, HubMaintenance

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
    """A fake transport: known pages answer 200, anything else 404."""

    def __init__(self, pages, error=None):
        self.pages = pages
        self.error = error
        self.last_headers = {"content-type": "text/html"}
        self.requests = []
        self.closed = 0

    def get(self, url, *, headers=None):
        self.requests.append(url)
        if self.error is not None:
            raise self.error
        if url in self.pages:
            return self.pages[url], 200, url
        raise HTTPFailure("HTTP 404", body=b"gone", status_code=404, permanent=True)

    def close(self):
        self.closed += 1


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.database = self.root / "fiverr-v7.sqlite"
        collect.start(self.database)
        self.db = sqlite3.connect(self.database)
        # The directory is not part of these runs: the listing below stands for it.
        self.db.execute("UPDATE queue SET status='done',ready_at=? ", (time.time() + 1e6,))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.folder.cleanup()

    def queue(self, *urls):
        with collect.transaction(self.database) as db:
            collect.add(db, urls, time.time())

    def run_site(self, site, workers=1, **options):
        collector = collect.Collector(
            self.database, self.root / "state", lambda: site, workers=workers, pause=0
        )
        return collector.run(until_idle=True, **options)

    def row(self, url):
        return self.db.execute(
            "SELECT status,attempts,ready_at,error FROM queue WHERE url=?", (url,)
        ).fetchone()

    def test_listing_gig_and_seller_are_saved_and_followed(self):
        self.queue(CATEGORY, GIG, SELLER)
        site = Site(PAGES)
        result = self.run_site(site, workers=2)
        for url in PAGES:
            self.assertEqual("done", self.row(url)[0], url)
        self.assertGreater(self.db.execute("SELECT count(*) FROM gigs").fetchone()[0], 10)
        self.assertGreater(
            self.db.execute("SELECT count(*) FROM listing_positions").fetchone()[0], 0
        )
        self.assertEqual(
            1,
            self.db.execute(
                "SELECT count(*) FROM gigs WHERE detail_observed_at IS NOT NULL"
            ).fetchone()[0],
        )
        # Pages the listing and the gig lead to were queued; the fake site has none of them,
        # so each 404 ends its page for good and leaves an incident.
        kinds = dict(self.db.execute("SELECT kind,count(*) FROM queue GROUP BY kind"))
        self.assertGreater(kinds["gig"], 10)
        self.assertIn("listing", kinds)
        failed = self.db.execute("SELECT count(*) FROM queue WHERE status='failed'").fetchone()
        self.assertEqual(failed[0], result["failed"])
        self.assertEqual(0, result["tasks"].get("pending", 0))
        incidents = list((self.root / "state" / "incidents").glob("*.json"))
        self.assertEqual(result["failed"], len(incidents))
        record = json.loads(incidents[0].read_text(encoding="utf-8"))
        self.assertEqual(404, record["http_status"])
        self.assertTrue((incidents[0].parent / record["body_file"]).is_file())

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
        self.assertGreaterEqual(site.closed, 1)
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

    def test_hub_maintenance_spends_no_attempt(self):
        self.queue(GIG)
        with patch.object(collect, "MAINTENANCE_PAUSE", 0):
            self.run_site(Site({}, HubMaintenance()), max_requests=1)
        status, attempts, _, _ = self.row(GIG)
        self.assertEqual(("pending", 0), (status, attempts))

    def test_start_resets_running_pages(self):
        self.queue(GIG)
        self.db.execute("UPDATE queue SET status='running' WHERE url=?", (GIG,))
        self.db.commit()
        collect.start(self.database)
        self.assertEqual("pending", self.row(GIG)[0])

    def test_gig_links_are_queued_without_their_query(self):
        self.queue(GIG + "?context_referrer=listing&pos=3")
        self.assertEqual("pending", self.row(GIG)[0])


class DirectoryTest(unittest.TestCase):
    def test_directory_leads_to_every_category_with_filters_and_sorts(self):
        data = directory.parse(DIRECTORY_BODY, collect.DIRECTORY)
        categories = {
            url.split("?")[0]
            for url in data["listings"]
            if len(url.split("?")[0].split("/")) >= 6  # https: '' host categories a b
        }
        urls = directory.leads_to(data)
        self.assertEqual(len(categories) * 10, len(urls))
        self.assertEqual(len(urls), len(set(urls)))
        self.assertIn(
            "https://www.fiverr.com/categories/graphics-design/game-art"
            "?ref=seller_language%3Auk&filter=rating&page=1",
            urls,
        )
        self.assertFalse(any(url.endswith("/categories/graphics-design?") for url in urls))


if __name__ == "__main__":
    unittest.main()
