"""Upwork database and collector: jobs by Upwork's id, versions only on change, new jobs only."""

import gzip
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from collector import workers
from collector.site import NEVER
from collector.gateway import HTTPFailure, Response
from collector.storage import RETRY_PAUSES
from upwork import collect, parser
from collector.storage import transaction
from collector.storage.walk import REREAD_PAUSE
from collector.storage.queue import queue_take
from upwork.db.core import NEWEST, prepare
from upwork.kinds import kind_of
from upwork.kinds.head import SOURCE
from upwork.kinds.search import search_key
from tests.paths import REPO_ROOT
from tests.upwork.test_server_data import nuxt

SEARCH = parser.BASE + "/nx/search/jobs/?sort=recency&per_page=50&page=1"
JOB = parser.BASE + "/jobs/~01"


def search_body(jobs, total=10000, query=None, published="2026-12-05T10:00:00Z"):
    root = dict(
        vuex=dict(
            jobsSearch=dict(
                jobs=[
                    dict(
                        ciphertext=identity,
                        title="Job " + identity,
                        description="Description " + identity,
                        publishedOn=published,
                    )
                    for identity in jobs
                ],
                paging=dict(total=total, offset=0, count=len(jobs)),
                jobsPerPage=10,
                searchQueryCache=dict(sort="recency", per_page="50", page="1", **(query or {})),
            )
        )
    )
    tiles = "".join(
        f'<article><a href="/jobs/{identity}">Job {identity}</a>Hourly: $20 - $40</article>'
        for identity in jobs
    )
    return ("<main>" + tiles + "</main>" + nuxt(root)).encode()


def job_body(
    description="Description", applicants=0, identity="~01", posted="2026-12-05T09:59:00Z"
):
    body = (
        '<script type="application/ld+json">'
        + json.dumps({"@type": "JobPosting", "title": "Job", "description": description})
        + "</script>"
    )
    details = dict(
        job=dict(
            ciphertext=identity,
            postedOn=posted,
            type=2,
            publishTime="2026-12-05T10:00:00Z",
            clientActivity=dict(totalApplicants=applicants),
        ),
        buyer=dict(isPaymentMethodVerified=True, stats=dict(hoursCount=0)),
    )
    return (body + nuxt(dict(vuex=dict(jobDetails=details)))).encode()


GONE = b"<html><main><div>This job is no longer available.</div></main></html>"


class UpworkDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.database = self.folder / "upwork.sqlite"
        prepare(self.database)

    def save(self, url, body, at, task=None):
        kind = kind_of(url, task)
        data = kind.parse(body, url)
        with transaction(self.database) as db:
            return kind.save(db, data, at)

    def rows(self, sql, *args):
        db = sqlite3.connect(self.database)
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def test_urls_choose_their_kind(self):
        self.assertEqual(kind_of(SEARCH).kind, "head")
        self.assertEqual(kind_of(SEARCH.replace("&page=1", "&page=2")).kind, "head")
        self.assertEqual(kind_of(SEARCH + "&category2_uid=1").kind, "search")
        self.assertEqual(kind_of(JOB).kind, "job")
        self.assertEqual(
            search_key(parser.BASE + "/nx/search/jobs/?page=3&sort=recency&q=video"),
            (parser.BASE + "/nx/search/jobs/?q=video&sort=recency", 3),
        )

    def test_a_card_is_kept_once_and_the_job_page_is_the_job(self):
        first = self.save(SEARCH, search_body(["~01", "~02"]), "2026-12-05T10:01:00+00:00")
        self.assertEqual([("job", "~01"), ("job_card", "~01")], first["created"][:2])
        again = self.save(SEARCH, search_body(["~01", "~02"], total=9), "2026-12-05T10:02:00+00:00")
        self.assertEqual((0, 0), (again["new"], again["versions"]))
        self.assertEqual(
            [("~01", None), ("~02", None)],
            self.rows("SELECT job_id, current_version_id FROM job ORDER BY job_id"),
        )
        self.assertEqual(2, self.rows("SELECT count(*) FROM job_card")[0][0])
        self.save(JOB, job_body(), "2026-12-05T10:03:00+00:00", "detail")
        row = self.rows(
            "SELECT title, availability, client_payment_verified FROM job_current"
            " WHERE job_id='~01'"
        )[0]
        self.assertEqual(("Job", "available", 1), row)

    def sample(self, name):
        """(URL, body) of a saved real page."""
        folder = REPO_ROOT / "tests/fixtures"
        meta = json.loads((folder / f"upwork/samples/{name}.json").read_text(encoding="utf-8"))
        return meta["url"], gzip.decompress((folder / meta["body"]).read_bytes())

    def test_a_private_job_keeps_the_description_and_skills_of_its_card(self):
        # Issue #40: the page of a private listing says nothing, the search says it all.
        url, body = self.sample("head-newest")
        self.save(url, body, "2026-12-07T14:21:00+00:00")
        identity = "~022129927004147399410"
        private = (
            b'<div class="unavailable-reason"><div class="reason-text">'
            b"<h4>This job is a private listing.</h4></div></div>"
        )
        self.save(parser.BASE + "/jobs/" + identity, private, "2026-12-07T14:22:00+00:00")
        row = self.rows(
            "SELECT j.availability, b.description, b.created_at, b.workload FROM job_current j"
            " JOIN job_brief b USING(job_id) WHERE job_id=?",
            identity,
        )[0]
        self.assertEqual("private", row[0])
        self.assertTrue(row[1].startswith("We are looking for somebody from US/Europe"))
        self.assertEqual(("2026-12-07T13:12:24.973Z", None), row[2:])
        self.assertEqual(
            [("AI Evaluation",)],
            self.rows(
                "SELECT name FROM job_brief_skill JOIN skill USING(skill_uid) WHERE job_id=?",
                identity,
            ),
        )
        self.assertEqual(10, self.rows("SELECT count(*) FROM job_brief")[0][0])
        self.assertLessEqual(
            {("part_time",), ("full_time",)},
            set(self.rows("SELECT DISTINCT workload FROM job_brief")),
        )
        self.assertEqual([], self.rows("SELECT field FROM unmapped_field WHERE entity='job_brief'"))

    def test_jobs_from_before_the_briefs_get_theirs_from_one_more_walk(self):
        self.save(SEARCH, search_body(["~01"]), "2026-12-27T10:01:00+00:00")
        category = "https://www.upwork.com/nx/search/jobs/?category2_uid=1&per_page=50&sort=recency"
        with transaction(self.database) as db:
            db.execute("DROP TABLE job_brief_skill")
            db.execute("DROP TABLE job_brief")
            for listing in (NEWEST, category):
                db.execute(
                    "INSERT INTO walk(listing, covered_at) VALUES(?, '2026-12-27T09:00:00+00:00')",
                    (listing,),
                )
        covered = "SELECT covered_at IS NULL FROM walk WHERE listing=?"
        prepare(self.database)
        self.assertEqual([(1,)], self.rows(covered, NEWEST))
        self.assertEqual([(0,)], self.rows(covered, category))
        self.assertEqual(1, self.rows("SELECT count(*) FROM job_card")[0][0])
        again = self.save(SEARCH, search_body(["~01"]), "2026-12-27T10:31:00+00:00")
        self.assertEqual([("job_brief", "~01")], again["created"])
        self.assertEqual([("Description ~01",)], self.rows("SELECT description FROM job_brief"))
        # Only once: the next start leaves the walk alone.
        with transaction(self.database) as db:
            db.execute("UPDATE walk SET covered_at='2026-12-27T10:00:00+00:00'")
        prepare(self.database)
        self.assertEqual([(0,)], self.rows(covered, NEWEST))

    def test_the_walk_of_the_newest_jobs_is_the_one_the_database_restarts(self):
        self.assertEqual(NEWEST, search_key(SOURCE)[0])

    def test_a_job_page_keeps_the_jobs_it_shows_as_similar(self):
        url, body = self.sample("job-022129879465803935872")
        first = self.save(url, body, "2026-12-07T14:00:00+00:00")
        self.save(url, body, "2026-12-07T15:00:00+00:00")
        self.assertEqual([("job", "~022129879465803935872")], first["created"])
        rows = self.rows(
            "SELECT s.position, t.similar_job_id, t.contract_type, t.budget_cents, t.created_at"
            " FROM job_similar s JOIN similar_job t USING(similar_job_id) ORDER BY 1"
        )
        self.assertEqual(4, len(rows))
        self.assertEqual(
            (1, "~022125608174742262992", "fixed", 10000, "2026-11-25T15:10:55+0000"), rows[0]
        )
        self.assertEqual(1, self.rows("SELECT count(*) FROM job_version")[0][0])

    def test_a_new_block_of_the_job_page_is_named(self):
        url, real = self.sample("job-022129879465803935872")
        self.save(url, real, "2026-12-07T14:00:00+00:00")
        named = "SELECT field FROM unmapped_field WHERE field LIKE 'jobDetails.%'"
        self.assertEqual([], self.rows(named))
        details = dict(
            job=dict(ciphertext="~01", postedOn="2026-12-05T09:59:00Z", type=2),
            auth=dict(isVisitor=True),
            bidRange=dict(low=10),
            isNewFlag=False,
        )
        body = (
            job_body().split(b'<script id="__NUXT_DATA__"')[0]
            + nuxt(dict(vuex=dict(jobDetails=details))).encode()
        )
        self.save(JOB, body, "2026-12-05T10:00:00+00:00", "detail")
        self.assertEqual([("jobDetails.bidRange",)], self.rows(named))

    def test_requirements_and_deliverables_are_rows(self):
        from upwork.kinds.job import lines, requirements

        rules = {
            "countries": ["Ukraine", {"name": "Poland", "id": 7}],
            "languages": [{"code": "de", "level": 3}],
            "timezones": [],
            "location": {"city": "Kyiv", "country": "Ukraine"},
            "localDescription": "0",
            "localFlexibilityDescription": "Two days in the office",
            "localMarket": True,
        }
        self.assertEqual(
            [
                ("country", "Ukraine"),
                ("country", "Poland"),
                ("language", "code: de; level: 3"),
                ("location", "city: Kyiv; country: Ukraine"),
                ("location_flexibility", "Two days in the office"),
            ],
            [(row["kind"], row["value"]) for row in requirements(rules)],
        )
        self.assertEqual([], requirements({}))
        self.assertEqual(
            [{"position": 1, "text": "A"}, {"position": 2, "text": "B"}], lines("A\n\nB", "text")
        )

    def test_qualifications_named_in_the_description_are_not_the_block(self):
        # 28 jobs had their skills and terms in job_qualification (issue #43).
        from upwork.fields import parse_dom_detail

        text = (
            "Title\nSummary\nWe need help.\nPreferred qualifications\nPython\n$150.00\n"
            "Fixed-price\nExpert\nExperience Level\nSkills and Expertise\nSQL\n%s"
            "Activity on this job\nProposals:\n5 to 10\nAbout the client\nMember since Jul 2, 2012"
        )
        block = "Preferred qualifications\nJob Success Score: At least 90%\n"
        page = {"job_id": "~01", "title": "Title", "url": JOB, "method": "hub_http_html"}
        for shown, expected in (("", None), (block, "Job Success Score: At least 90%")):
            fields = parse_dom_detail(dict(page, main_text=text % shown), strict_id=False)
            self.assertEqual(expected, fields["preferred_qualifications_raw"])

    def test_jobs_collected_before_the_rule_get_their_second_reading(self):
        recent = "2026-12-27T10:00:00Z"
        late = "2027-01-05T10:00:00+00:00"
        jobs = {
            "~01": (recent, "2026-12-27T12:00:00+00:00"),  # due 03.01
            "~02": ("2026-12-20T10:00:00Z", "2026-12-27T12:00:00+00:00"),  # before COLLECT_FROM
            "~03": (recent, late),  # had its second reading
        }
        never = time.time() + NEVER
        for identity, (published, read) in jobs.items():
            url = parser.BASE + "/jobs/" + identity
            body = job_body(identity=identity).replace(b"2026-12-05T10:00:00Z", published.encode())
            self.save(url, body, read, "detail")
            with transaction(self.database) as db:
                db.execute(
                    "INSERT INTO queue VALUES(?,'job','done',0,?,NULL,?,?)",
                    (url, never, read, read),
                )
        for _ in range(2):  # a second start changes nothing
            collect.prepare_jobs(self.database)
            ready = dict(self.rows("SELECT substr(url,-3), ready_at FROM queue"))
            self.assertEqual({"~01": 1798970400.0, "~02": never, "~03": never}, ready)

    def test_the_outcome_of_a_job_is_its_first_and_last_reading(self):
        self.save(JOB, job_body(applicants=3), "2026-12-05T11:00:00+00:00", "detail")
        self.assertEqual([], self.rows("SELECT * FROM job_outcome"))
        self.save(JOB, job_body(applicants=40), "2026-12-12T11:00:00+00:00", "detail")
        outcome = "SELECT first_proposals, last_proposals, last_availability FROM job_outcome"
        self.assertEqual([(3, 40, "available")], self.rows(outcome))
        self.save(JOB, GONE, "2026-12-13T11:00:00+00:00", "detail")
        self.assertEqual([(3, None, "no_longer_available")], self.rows(outcome))

    def test_a_real_job_page_fills_columns_and_names_what_it_cannot(self):
        # A real visitor job page (sample from 07.12.2026, issue #141): client facts and
        # segments are columns and rows; there is no JSON column; fields without a column
        # are named in unmapped_field.
        sample = REPO_ROOT / "tests/fixtures/upwork/samples/job-022129879465803935872.json"
        meta = json.loads(sample.read_text(encoding="utf-8"))
        body = gzip.decompress((REPO_ROOT / "tests/fixtures" / meta["body"]).read_bytes())
        self.save(meta["url"], body, "2026-12-07T14:00:00+00:00")
        row = self.rows(
            "SELECT client_spent_cents, client_reviews, client_hours, client_assignments,"
            " client_utc_offset_minutes, client_country, job_status FROM job_current"
        )[0]
        self.assertEqual((61476363, 2230, 32102.67, 5039, -420, "United States", 1), row)
        self.assertEqual([("US",)], self.rows("SELECT client_country_code FROM job_current"))

    def test_the_title_is_the_visible_heading_and_hours_a_week_are_kept(self):
        # Issue #145: JSON-LD appends " - Contract to Hire"; the page's heading does not.
        sample = REPO_ROOT / "tests/fixtures/upwork/samples/job-022129927970999228222.json"
        meta = json.loads(sample.read_text(encoding="utf-8"))
        body = gzip.decompress((REPO_ROOT / "tests/fixtures" / meta["body"]).read_bytes())
        self.save(meta["url"], body, "2026-12-07T14:00:00+00:00")
        title, hire, country = self.rows(
            "SELECT title, contract_to_hire, client_country_code FROM job_current"
        )[0]
        self.assertEqual("Shopify Product Upload Specialist – 800 Bulk Products", title)
        self.assertEqual((1, "IN"), (hire, country))
        self.assertEqual(
            [("Employment", "One-time project", "EMPLOYMENT_PROJECT")],
            self.rows("SELECT name, label, value FROM job_segment"),
        )
        columns = [name for (_, name, *_) in self.rows("PRAGMA table_info(job_version)")]
        self.assertNotIn("raw_tail", columns)
        self.assertIn(("buyer.jobs",), self.rows("SELECT field FROM unmapped_field"))

    def test_visible_questions_and_qualifications_are_rows(self):
        from upwork.kinds.job import lines

        text = "1. Why you?\n\n2. Portfolio link?\n"
        self.assertEqual(
            [
                {"position": 1, "question": "1. Why you?"},
                {"position": 2, "question": "2. Portfolio link?"},
            ],
            lines(text, "question"),
        )
        self.assertEqual([], lines(None, "text"))

    def test_a_job_gets_a_version_only_when_its_page_changes(self):
        self.save(JOB, job_body(applicants=0), "2026-12-05T10:00:00+00:00", "detail")
        self.save(JOB, job_body(applicants=0), "2026-12-05T11:00:00+00:00", "detail")
        self.save(JOB, job_body(applicants=5), "2026-12-05T12:00:00+00:00", "detail")
        self.assertEqual(
            self.rows("SELECT observed_at,last_seen_at FROM job_version ORDER BY observed_at"),
            [
                ("2026-12-05T10:00:00+00:00", "2026-12-05T11:00:00+00:00"),
                ("2026-12-05T12:00:00+00:00", "2026-12-05T12:00:00+00:00"),
            ],
        )

    def test_closed_job_is_a_version_of_its_own_and_keeps_the_history(self):
        self.save(JOB, job_body(), "2026-12-05T10:00:00+00:00", "detail")
        self.save(JOB, GONE, "2026-12-06T10:00:00+00:00", "detail")
        self.assertEqual(
            [("no_longer_available",)],
            self.rows("SELECT availability FROM job_current"),
        )
        self.assertEqual(2, self.rows("SELECT count(*) FROM job_version")[0][0])

    def test_kinds_and_db_stay_offline_and_registered(self):
        import ast

        from tests.paths import SOURCE_ROOT
        from upwork.kinds import BY_KIND

        forbidden = ("transport", "network", "gateway", "store", "watch", "details", "http")
        for folder in ("kinds", "db"):
            for path in (SOURCE_ROOT / "upwork" / folder).glob("*.py"):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom) and node.module:
                        last = node.module.split(".")[-1]
                        self.assertNotIn(last, forbidden, f"{path.name} imports {node.module}")
                if folder == "kinds" and path.stem != "__init__":
                    self.assertIn(path.stem, BY_KIND, f"{path.name} is not registered")

    def test_other_layouts_are_refused(self):
        other = self.folder / "other.sqlite"
        db = sqlite3.connect(other)
        db.execute("CREATE TABLE x(y)")
        db.commit()
        db.close()
        with self.assertRaises(ValueError):
            prepare(other)


class FakeUpwork:
    def __init__(self, pages):
        self.pages = pages
        self.requests = []

    def get(self, url):
        self.requests.append(url)
        if url in self.pages:
            return Response(200, url, self.pages[url], {})
        raise HTTPFailure("HTTP 404", body=b"gone", status_code=404)


def page_url(number):
    return SEARCH.replace("page=1", f"page={number}")


class UpworkCollectTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.database = self.folder / "upwork.sqlite"

    def run_site(self, pages):
        site = FakeUpwork(pages)
        run = workers.Collector(
            collect.site(page=site.get), self.database, self.folder / "state", workers=1
        )
        run.run(until_idle=True)
        return site.requests

    def queue(self):
        db = sqlite3.connect(self.database)
        try:
            return dict(db.execute("SELECT url,status FROM queue").fetchall())
        finally:
            db.close()

    def test_new_jobs_are_queued_and_paging_stops_at_a_known_job(self):
        head = search_body(["~01", "~02"]).replace(b'page="1"', b'page="1"')
        pages = {SEARCH: head, JOB: job_body(), parser.BASE + "/jobs/~02": job_body(identity="~02")}
        requests = self.run_site(pages)
        self.assertIn(JOB, requests)
        self.assertEqual("done", self.queue()[JOB])
        # Both cards were new, so the head woke its next page (absent here: a 404).
        self.assertEqual(requests.count(SEARCH), 1)

    def test_the_seed_is_never_given_up_and_a_start_revives_it(self):
        # Issue #148: a dead head would stop the discovery of new jobs for good.
        self.run_site({})
        db = sqlite3.connect(self.database)
        try:
            for _ in range(len(RETRY_PAUSES) + 2):
                db.execute("UPDATE queue SET ready_at=0 WHERE url=?", (collect.SOURCE,))
                db.commit()
                self.run_site({})
            status, attempts = db.execute(
                "SELECT status,attempts FROM queue WHERE url=?", (collect.SOURCE,)
            ).fetchone()
            self.assertEqual("pending", status)
            self.assertGreater(attempts, len(RETRY_PAUSES))
            # A seed given up by an older collector is ready again after a start.
            db.execute("UPDATE queue SET status='failed' WHERE url=?", (collect.SOURCE,))
            db.commit()
            workers.start(collect.site(), self.database)
            status, attempts, ready_at = db.execute(
                "SELECT status,attempts,ready_at FROM queue WHERE url=?", (collect.SOURCE,)
            ).fetchone()
            self.assertEqual(("pending", 0), (status, attempts))
            self.assertLessEqual(ready_at, time.time())
        finally:
            db.close()

    def test_refresh_times(self):
        self.assertEqual(collect.HEAD_POLL, collect.refresh("head", {"cards": []}))
        self.assertEqual(collect.DAY, collect.refresh("search", {"page": 1}))
        self.assertEqual(NEVER, collect.refresh("search", {"page": 2}))
        self.assertEqual(NEVER, collect.refresh("head", {"page": 2}))

    def test_a_job_page_is_read_again_once_a_week_after_publication(self):
        # ADR-0022: how the job ended.
        def pause(days):
            at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - days * collect.DAY))
            return collect.refresh(
                "job", {"availability": "available", "published_at": at, "data": {}}
            )

        self.assertAlmostEqual(6 * collect.DAY, pause(1), delta=5)
        self.assertEqual(NEVER, pause(7.01))
        self.assertEqual(NEVER, collect.refresh("job", {"availability": "private"}))

    def test_head_pause_follows_the_rate_of_new_jobs(self):
        def page(minutes):
            # Newest first: jobs published this many minutes before the newest one.
            return {
                "cards": [
                    {"published_at": "2026-12-08T10:%02d:00.000Z" % (59 - m)} for m in minutes
                ]
            }

        # 50 jobs over 20 minutes: read again in 10, when about 25 are new.
        self.assertEqual(600, collect.refresh("head", page([0, 5, 20])))
        # Many new jobs: never sooner than HEAD_MIN.
        self.assertEqual(collect.HEAD_MIN, collect.refresh("head", page([0, 0, 1])))
        # Few new jobs: the pause grows, up to HEAD_MAX (also on a page of an older listing, issue #36).
        days = {"cards": [{"published_at": "2026-12-08T10:00:00Z"}]}
        days["cards"].append({"published_at": "2026-12-01T10:00:00+00:00"})
        self.assertEqual(collect.HEAD_MAX, collect.refresh("head", days))
        # An old job among fresh ones (issue #162): 10 jobs a minute apart and 3 from days
        # before; the pause follows the fresh jobs, not the whole span.
        mixed = page(range(10))
        mixed["cards"] += [{"published_at": "2026-12-0%dT09:00:00Z" % d} for d in (5, 6, 7)]
        self.assertEqual(360, collect.refresh("head", mixed))
        # One publication time or none tells no rate.
        self.assertEqual(collect.HEAD_POLL, collect.refresh("head", page([0])))
        self.assertEqual(collect.HEAD_POLL, collect.refresh("head", {"cards": [{}, {}]}))

    def test_follow_queues_new_jobs_and_starts_lost_finer_searches_again(self):
        kind = kind_of(SEARCH)
        data = kind.parse(search_body(["~01", "~02"]), SEARCH)
        data["next_url"] = page_url(2)
        data["splits"] = [SEARCH + "&t=0"]
        following = collect.follow(kind, data, [("job", "~01")])
        self.assertEqual(([JOB], []), (following.add, following.wake))
        self.assertEqual([SEARCH + "&t=0"], following.revive)

    def test_a_search_page_as_a_step_of_a_walk(self):
        data = kind_of(SEARCH).parse(search_body(["~01", "~02"]), SEARCH)
        data["next_url"] = page_url(2)
        page = collect.walk("head", data, [])
        self.assertEqual((True, False, True), (page.first, page.new, page.cut))
        self.assertEqual(page_url(2), page.next_url)
        # A finer search covers what this one does not reach.
        self.assertFalse(collect.walk("head", dict(data, splits=[SEARCH]), []).cut)
        # Upwork shows 5000 jobs of a search, whatever its last page links to.
        self.assertIsNone(collect.walk("search", dict(data, page=500), []).next_url)
        self.assertIsNone(collect.walk("job", {}, []))
        # A search of 10 jobs a page (before issue #148) has a twin of 50, which is walked.
        old = data["search_url"].replace("per_page=50&", "")
        self.assertIsNone(collect.walk("head", dict(data, search_url=old), []))


class Listing:
    """A fake Upwork whose newest-first search grows: job N was published at minute N."""

    SIZE = 10

    def __init__(self):
        self.count = 0
        self.broken = set()
        self.part = None  # the only jobs the site shows, a part of the listing
        self.stale = {}  # page number -> how many jobs the listing it is answered from has

    def get(self, url):
        if "/jobs/~" in url:
            return Response(200, url, job_body(identity=url.rsplit("/", 1)[1]), {})
        number = int(url.rsplit("page=", 1)[1])
        if number in self.broken:
            raise HTTPFailure("HTTP 404", body=b"gone", status_code=404)
        count = self.stale.pop(number, self.count)
        newest = count - (number - 1) * self.SIZE
        shown = self.part or range(newest, max(newest - self.SIZE, 0), -1)
        total = len(self.part) if self.part else self.count
        jobs = [
            dict(
                ciphertext=f"~0{n}",
                title=f"Job {n}",
                description=f"Description {n}",
                publishedOn=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(1.7984e9 + n * 60)),
            )
            for n in shown
        ]
        search = dict(
            jobs=jobs,
            paging=dict(total=total, offset=(number - 1) * self.SIZE, count=self.SIZE),
            jobsPerPage=self.SIZE,
            searchQueryCache=dict(sort="recency", per_page="50", page=str(number)),
        )
        following = page_url(number + 1).replace("&", "&amp;")
        link = (
            f'<a rel="next" href="{following}">Next</a>'
            if shown and shown[-1] > 1 and not self.part
            else ""
        )
        body = "<main>" + link + "</main>" + nuxt(dict(vuex=dict(jobsSearch=search)))
        return Response(200, url, body.encode(), {})


class OutageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.database = self.folder / "upwork.sqlite"
        self.upwork = Listing()

    def run_after(self, new_jobs, max_requests=None):
        """The computer is off while new_jobs appear, then the collector runs (and is stopped
        after max_requests)."""
        self.upwork.count += new_jobs
        if self.database.exists():
            with transaction(self.database) as db:
                db.execute("UPDATE queue SET ready_at=0 WHERE url=?", (collect.SOURCE,))
        run = workers.Collector(
            collect.site(page=self.upwork.get), self.database, self.folder / "state", workers=1
        )
        run.run(until_idle=True, max_requests=max_requests)

    def missing(self):
        with transaction(self.database) as db:
            rows = db.execute("SELECT job_id FROM job WHERE current_version_id IS NOT NULL")
            known = {row[0] for row in rows}
        return [n for n in range(1, self.upwork.count + 1) if f"~0{n}" not in known]

    def test_a_stop_while_catching_up_leaves_no_gap(self):
        self.run_after(30)
        self.assertEqual([], self.missing())
        self.run_after(60, max_requests=2)  # off again after two pages
        self.assertEqual(60, len(self.missing()))
        self.run_after(70)
        self.run_after(0)
        self.assertEqual([], self.missing())

    def test_the_next_page_of_new_jobs_is_read_before_waiting_job_pages(self):
        # On 27.12 page 2 waited behind 410 jobs, under the kind it had before.
        self.run_after(30, max_requests=1)
        with transaction(self.database) as db:
            db.execute("UPDATE queue SET kind='search' WHERE url=?", (page_url(2),))
        workers.start(collect.site(), self.database)
        task = queue_take(self.database, time.time(), collect.ORDER)
        self.assertEqual((page_url(2), "head"), (task["url"], task["kind"]))

    def test_a_start_reads_the_newest_jobs_whatever_was_planned(self):
        self.run_after(30)
        with transaction(self.database) as db:
            db.execute("UPDATE queue SET ready_at=?", (time.time() + 86400,))
        workers.start(collect.site(), self.database)
        task = queue_take(self.database, time.time(), collect.ORDER)
        self.assertEqual((collect.SOURCE, "head"), (task["url"], task["kind"]))
        self.assertIsNone(queue_take(self.database, time.time(), collect.ORDER))

    def test_a_part_of_the_search_leaves_no_gap(self):
        # The same address showed 6688 jobs instead of 72380: a fresh one, then old ones.
        self.run_after(300)
        self.upwork.part = [380, 200, 150, 100, 50]
        self.run_after(80)
        self.assertEqual(79, len(self.missing()))
        self.upwork.part = None
        self.run_after(0)
        self.assertEqual([], self.missing())

    def test_a_page_of_an_older_search_leaves_no_gap(self):
        self.run_after(60)
        self.upwork.stale = {2: 60}
        self.run_after(100)
        with transaction(self.database) as db:
            ready = db.execute("SELECT ready_at FROM queue WHERE url=?", (page_url(2),)).fetchone()
            self.assertAlmostEqual(time.time() + REREAD_PAUSE, ready[0], delta=60)
            db.execute("UPDATE queue SET ready_at=0 WHERE url=?", (page_url(2),))
        self.assertNotEqual([], self.missing())
        self.run_after(0)
        self.assertEqual([], self.missing())

    def test_a_page_lost_in_an_earlier_walk_is_read_again(self):
        self.upwork.broken = {2}
        self.run_after(30)
        self.assertEqual(20, len(self.missing()))
        self.upwork.broken = set()
        self.run_after(5)
        self.assertEqual([], self.missing())


if __name__ == "__main__":
    unittest.main()
