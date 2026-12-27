"""Freelancehunt on the shared collector and database: real pages, offline.

The samples (tests/fixtures/freelancehunt/samples) are real answers of the site: the API
feed, a project page, profiles, a reviews page and portfolio works. A fake adapter serves
them; the tests check what lands in the tables, what is queued and the refresh rules.
"""

import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from collector import workers as shared
from collector import samples
from collector.site import NEVER
from freelancehunt import collect, urls
from freelancehunt.db.core import prepare
from freelancehunt.fields import money, unit, utc
from freelancehunt.kinds import BY_KIND, kind_of
from collector.gateway import HTTPFailure, Response
from collector.storage import transaction

LOADED = {
    sample["kind"] + ":" + path.stem: sample for path, sample in samples.load("freelancehunt")
}


def sample(name):
    return next(value for key, value in LOADED.items() if key.endswith(name))


FEED = sample("feed-skill-192")
PROJECT = sample("project-logo-shop")
EMPLOYER = sample("employer-company")
FREELANCER = sample("freelancer-web-developer")
REVIEWS = sample("reviews-employer-page-1")
WORK = sample("work-video")


class Site:
    """A fake Freelancehunt adapter: the samples answer 200, anything else 404."""

    def __init__(self, *chosen):
        self.pages = {item["url"]: samples.body_of(item) for item in chosen}
        self.requests = []

    def get(self, url):
        self.requests.append(url)
        if url in self.pages:
            return Response(200, url, self.pages[url], {"content-type": "text/html"})
        raise HTTPFailure("HTTP 404", body=b"gone", status_code=404)


class Database(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.database = self.root / "freelancehunt.sqlite"
        shared.start(collect.site(), self.database)
        self.db = sqlite3.connect(self.database)
        # The seeded feed is not part of these runs unless a test queues it.
        self.db.execute("UPDATE queue SET status='done',ready_at=?", (time.time() + 1e6,))
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.folder.cleanup()

    def queue(self, *addresses):
        with transaction(self.database) as db:
            shared.add(collect.site(), db, addresses, time.time())

    def run_site(self, site, **options):
        collector = shared.Collector(
            collect.site(page=site.get), self.database, self.root / "state", workers=1
        )
        return collector.run(until_idle=True, **options)

    def one(self, sql, *values):
        return self.db.execute(sql, values).fetchone()


class FeedTest(Database):
    def test_feed_projects_are_typed_rows_with_lists_and_lookups(self):
        self.queue(FEED["url"])
        self.run_site(Site(FEED))
        self.assertEqual(26, self.one("SELECT count(*) FROM project_current")[0])
        row = self.one(
            "SELECT title,status_id,budget_cents,currency,employer_login,published_at,"
            "expires_at FROM project_current WHERE project_id=1657803"
        )
        self.assertTrue(row[0].startswith("Stworzenie 5 profesjonalnych"))
        self.assertEqual((11, None, None, "user109"), row[1:5])
        self.assertEqual("2026-10-08T12:58:37+00:00", row[5])
        self.assertEqual("2026-10-22T12:58:37+00:00", row[6])
        budgets = self.db.execute(
            "SELECT budget_cents,currency FROM project_current WHERE budget_cents IS NOT NULL"
        ).fetchall()
        self.assertIn((3000, "EUR"), budgets)
        self.assertIn((45000, "PLN"), budgets)
        skills = self.db.execute(
            "SELECT s.skill_id,s.name FROM project_current p JOIN project_skill ps "
            "ON ps.version_id=p.version_id JOIN skill s USING(skill_id) "
            "WHERE p.project_id=1657803"
        ).fetchall()
        self.assertEqual({(192, "AI створення відео"), (144, "Відеореклама")}, set(skills))
        self.assertEqual(
            "Прийом ставок", self.one("SELECT name FROM project_status WHERE status_id=11")[0]
        )
        self.assertEqual(3, self.one("SELECT count(*) FROM project_update")[0])
        # Every project page and every employer is queued once.
        kinds = dict(self.db.execute("SELECT kind,count(*) FROM queue GROUP BY kind"))
        self.assertEqual(26, kinds["project"])
        self.assertGreater(kinds["employer"], 10)

    def test_unchanged_feed_makes_no_new_versions(self):
        data = BY_KIND["feed"].parse(samples.body_of(FEED), FEED["url"])
        with transaction(self.database) as db:
            first = BY_KIND["feed"].save(db, data, "2026-12-07T00:00:00+00:00")
        with transaction(self.database) as db:
            again = BY_KIND["feed"].save(db, data, "2026-12-07T01:00:00+00:00")
        employers = self.one("SELECT count(*) FROM employer_feed")[0]
        # A project, its feed counters, and each employer's summary.
        self.assertEqual((52 + employers,) * 2, (first["new"], first["versions"]))
        self.assertEqual((0, 0), (again["new"], again["versions"]))
        self.assertEqual(26, self.one("SELECT count(*) FROM project_version")[0])

    def test_the_feed_gives_the_bid_counter_and_the_employers_summary(self):
        self.queue(FEED["url"])
        self.run_site(Site(FEED))
        row = self.one(
            "SELECT f.bids_count,e.rating,e.average_grade,e.positive_reviews,e.negative_reviews,"
            "e.projects_completed,e.profile_id FROM project_current p"
            " JOIN project_feed_current f USING(project_id)"
            " JOIN employer_feed_current e ON e.login=p.employer_login"
            " WHERE p.project_id=1657803"
        )
        self.assertEqual((21, 40, None, 0, 0, 0, 2049389), row)
        # The API grades out of 10.
        self.assertEqual(10, self.one("SELECT max(average_grade) FROM employer_feed_current")[0])

    def test_a_new_bid_adds_a_feed_version_and_leaves_the_project_as_it_is(self):
        payload = json.loads(samples.body_of(FEED))
        for moment, bids in (("2026-12-07T00:00:00+00:00", 21), ("2026-12-07T01:00:00+00:00", 22)):
            payload["data"][0]["attributes"]["bid_count"] = bids
            data = BY_KIND["feed"].parse(json.dumps(payload).encode(), FEED["url"])
            with transaction(self.database) as db:
                saved = BY_KIND["feed"].save(db, data, moment)
        self.assertEqual((0, 1), (saved["new"], saved["versions"]))
        history = self.db.execute(
            "SELECT bids_count FROM project_feed_version WHERE project_id=1657803 ORDER BY observed_at"
        ).fetchall()
        self.assertEqual([(21,), (22,)], history)
        self.assertEqual(26, self.one("SELECT count(*) FROM project_version")[0])

    def test_a_database_without_the_feed_tables_gets_them_when_opened(self):
        for table in ("project_feed", "employer_feed"):
            self.db.execute(f"DROP VIEW {table}_current")
            self.db.execute(f"UPDATE {table} SET current_version_id=NULL")
            self.db.execute(f"DROP TABLE {table}_version")
            self.db.execute(f"DROP TABLE {table}")
        self.db.commit()
        prepare(self.database)
        self.assertEqual(0, self.one("SELECT count(*) FROM project_feed_current")[0])
        self.assertEqual(0, self.one("SELECT count(*) FROM employer_feed_current")[0])

    def test_a_lost_feed_page_is_read_again_when_the_page_before_names_it(self):
        following = json.loads(samples.body_of(FEED))
        following["links"]["next"] = urls.FEED + "&page%5Bnumber%5D=2"
        self.queue(following["links"]["next"])
        self.db.execute("UPDATE queue SET status='gone' WHERE url=?", (following["links"]["next"],))
        self.db.commit()
        self.queue(FEED["url"])
        site = Site(FEED)
        site.pages[FEED["url"]] = json.dumps(following).encode()
        self.run_site(site)
        self.assertIn(following["links"]["next"], site.requests)


class PagesTest(Database):
    def test_project_page_saves_bids_attachments_and_leads_to_people(self):
        self.queue(PROJECT["url"])
        self.run_site(Site(PROJECT))
        page = self.one(
            "SELECT title,bids_count,bids_shown,bids_hidden_notice,views,status_id,"
            "employer_login FROM project_page_current"
        )
        self.assertEqual("Логотип магазину", page[0].split(" ")[0] + " " + page[0].split(" ")[1])
        self.assertEqual(page[2], self.one("SELECT count(*) FROM bid_current")[0])
        self.assertGreater(page[2], 0)
        self.assertEqual(11, page[5])
        bid = self.one(
            "SELECT project_id,freelancer_login,amount_cents,currency,days,published_at,comment "
            "FROM bid_current ORDER BY bid_id LIMIT 1"
        )
        self.assertEqual(1668209, bid[0])
        self.assertTrue(bid[1])
        self.assertEqual("UAH", bid[3])
        self.assertTrue(bid[5].endswith("+00:00"))
        # The fake site has no profiles: they were queued, tried and ended as 404.
        queued = {row[0] for row in self.db.execute("SELECT kind FROM queue")}
        self.assertLessEqual({"employer", "freelancer"}, queued)

    def test_project_attachments_go_to_the_media_queue(self):
        data = BY_KIND["project"].parse(*self.body_and_url("project-no-bids"))
        self.assertEqual(0, len(data["bids"]))
        self.assertIsNone(data["bids_count"])
        self.assertEqual(0, data["bids_hidden_notice"])
        files = collect.media_wanted("project", data)
        self.assertEqual([item["url"] for item in data["attachments"]], files)

    def body_and_url(self, name):
        item = sample(name)
        return samples.body_of(item), item["url"]

    def test_employer_profile_and_its_reviews(self):
        self.queue(EMPLOYER["url"])
        self.run_site(Site(EMPLOYER, REVIEWS))
        employer = self.one(
            "SELECT profile_id,company,projects_completed,freelancers_hired,safe_projects,"
            "grade_payment,reviews_count,freelancer_login FROM employer_current"
        )
        self.assertEqual((594394, "Outsource2ukraine", 21, 14, 20, 5.0, 19), employer[:7])
        self.assertEqual("user007", employer[7])
        reviews = self.db.execute(
            "SELECT about,employer_login,grade,budget_cents,currency,created_at FROM review_current"
        ).fetchall()
        self.assertEqual(
            json.loads(samples.body_of(REVIEWS))["totalItemCount"] >= len(reviews), True
        )
        self.assertTrue(reviews)
        self.assertTrue(all(row[0] == "employer" and row[1] == "user018" for row in reviews))
        self.assertTrue(all(row[5].endswith("+00:00") for row in reviews))

    def test_freelancer_profile_lists_and_works(self):
        self.queue(FREELANCER["url"])
        self.run_site(Site(FREELANCER, WORK))
        row = self.one(
            "SELECT profile_id,projects,rating,success_rate,grade_quality,portfolio_count,"
            "reviews_count,headline FROM freelancer_current"
        )
        self.assertEqual((268207, 96, 6165, 100, 5.0, 5, 103, "Создание сайтов под ключ"), row)
        skill = self.one(
            "SELECT skill_group,skill_slug,name,price_cents,currency,price_unit "
            "FROM freelancer_skill ORDER BY position LIMIT 1"
        )
        self.assertEqual(
            (
                "Программирование",
                "veb-programmirovanie",
                "Веб-программирование",
                50000,
                "UAH",
                "hour",
            ),
            skill,
        )
        self.assertEqual(5, self.one("SELECT count(*) FROM freelancer_work")[0])
        queued = dict(self.db.execute("SELECT kind,count(*) FROM queue GROUP BY kind"))
        self.assertEqual(5, queued["work"])
        self.assertEqual(1, queued["reviews"])

    def test_work_page_and_its_files(self):
        data = BY_KIND["work"].parse(samples.body_of(WORK), WORK["url"])
        self.assertEqual("user002", data["freelancer_login"])
        self.assertEqual([("video", 1)], [(item["media_type"], 1) for item in data["media"]])
        self.assertEqual(59, data["views"])
        self.assertEqual("2026-11-19T11:56:40+00:00", data["uploaded_at"])
        self.assertEqual(collect.media_wanted("work", data), [data["media"][0]["url"]])


class RulesTest(unittest.TestCase):
    def test_queue_urls_are_canonical(self):
        cases = {
            "https://freelancehunt.com/ua/project/x/12.html?utm=1": (
                "https://freelancehunt.com/project/x/12.html",
                "project",
            ),
            "https://freelancehunt.com/ru/freelancer/abc.html#reviews": (
                "https://freelancehunt.com/freelancer/abc.html",
                "freelancer",
            ),
            "https://freelancehunt.com/profile/dofetchreviews/about/developer/profile/7": (
                "https://freelancehunt.com/profile/dofetchreviews/about/developer/profile/7?page=1",
                "reviews",
            ),
            "https://freelancehunt.com/projects": (None, None),
            "https://evil.example/project/x/12.html": (None, None),
        }
        for address, expected in cases.items():
            self.assertEqual(expected, collect.queue_url(address), address)
        self.assertEqual("feed", kind_of(urls.FEED).kind)

    def test_refresh(self):
        self.assertEqual(collect.FEED_POLL, collect.refresh("feed", {"page": 1}))
        self.assertEqual(collect.FEED_DEEPER, collect.refresh("feed", {"page": 2}))
        self.assertEqual(collect.PROJECT_REFRESH, collect.refresh("project", {"status_id": 11}))
        self.assertEqual(NEVER, collect.refresh("project", {"status_id": 21}))
        self.assertEqual(7 * 86400, collect.refresh("freelancer", {}))

    def test_fields(self):
        self.assertEqual((4750000, "UAH"), money("47 500 UAH"))
        self.assertEqual((None, None), money("Не указан"))
        self.assertEqual("hour", unit("500 UAH за час"))
        self.assertEqual("project", unit("5000 UAH за проект"))
        self.assertIsNone(utc("2026-10-08T15:58:37"))

    def test_reviews_of_another_profile_are_refused(self):
        body = json.dumps(
            {
                "ok": True,
                "totalItemCount": 1,
                "pageCount": 1,
                "items": [{"reviewId": 5, "employer": {"id": 2, "login": "other"}}],
            }
        ).encode()
        url = urls.reviews_url("employer", 1)
        with self.assertRaisesRegex(ValueError, "another_profile"):
            BY_KIND["reviews"].parse(body, url)

    def test_reviews_lead_to_the_next_page_only(self):
        body = json.dumps({"ok": True, "totalItemCount": 0, "pageCount": 3, "items": []}).encode()
        data = BY_KIND["reviews"].parse(body, urls.reviews_url("developer", 9, 2))
        self.assertEqual([urls.reviews_url("developer", 9, 3)], BY_KIND["reviews"].leads_to(data))
        data = BY_KIND["reviews"].parse(body, urls.reviews_url("developer", 9, 3))
        self.assertEqual([], BY_KIND["reviews"].leads_to(data))


if __name__ == "__main__":
    unittest.main()
