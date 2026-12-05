"""Upwork v2: kinds/ save pages by Upwork's job id, journals keep changes, replay is offline."""

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from fl_curiosity.upwork import parser, replay
from fl_curiosity.upwork.db.core import prepare, transaction
from fl_curiosity.upwork.kinds import kind_of
from fl_curiosity.upwork.kinds.search import search_key
from fl_curiosity.tests.upwork.test_server_data import nuxt

SEARCH = parser.BASE + "/nx/search/jobs/?sort=recency&page=1"
JOB = parser.BASE + "/jobs/~01"


def search_body(jobs, total=10000):
    root = dict(
        vuex=dict(
            jobsSearch=dict(
                jobs=[
                    dict(
                        ciphertext=identity,
                        title="Job " + identity,
                        description="Description " + identity,
                        publishedOn="2026-12-05T10:00:00Z",
                    )
                    for identity in jobs
                ],
                paging=dict(total=total, offset=0, count=len(jobs)),
                jobsPerPage=10,
                searchQueryCache=dict(sort="recency", page="1"),
            )
        )
    )
    tiles = "".join(
        f'<article><a href="/jobs/{identity}">Job {identity}</a>Hourly: $20 - $40</article>'
        for identity in jobs
    )
    return ("<main>" + tiles + "</main>" + nuxt(root)).encode()


def job_body(description="Description", applicants=0):
    body = (
        '<script type="application/ld+json">'
        + json.dumps({"@type": "JobPosting", "title": "Job", "description": description})
        + "</script>"
    )
    details = dict(
        job=dict(
            ciphertext="~01",
            publishTime="2026-12-05T10:00:00Z",
            clientActivity=dict(totalApplicants=applicants),
        ),
        buyer=dict(isPaymentMethodVerified=True, stats=dict(hoursCount=0)),
    )
    return (body + nuxt(dict(vuex=dict(jobDetails=details)))).encode()


GONE = b"<html><main><div>This job is no longer available.</div></main></html>"


class UpworkV2Tests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.database = self.folder / "upwork-v2.sqlite"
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
        self.assertEqual(kind_of(SEARCH).kind, "search")
        self.assertEqual(kind_of(JOB).kind, "job")
        self.assertEqual(kind_of(parser.BASE + "/freelance-jobs/video-editing/").kind, "search")
        self.assertIsNone(kind_of(parser.BASE + "/freelance-jobs/"))
        self.assertEqual(
            search_key(parser.BASE + "/nx/search/jobs/?page=3&sort=recency&q=video"),
            (parser.BASE + "/nx/search/jobs/?q=video&sort=recency", 3),
        )

    def test_search_cards_then_job_page_fill_one_row_by_job_id(self):
        self.save(SEARCH, search_body(["~01", "~02"]), "2026-12-05T10:01:00+00:00")
        self.assertEqual(
            self.rows("SELECT job_id,position FROM search_positions ORDER BY position"),
            [("~01", 1), ("~02", 2)],
        )
        self.assertEqual(
            self.rows("SELECT job_id,detail_observed_at FROM jobs ORDER BY job_id"),
            [("~01", None), ("~02", None)],
        )
        self.save(JOB, job_body(), "2026-12-05T10:02:00+00:00", "detail")
        row = self.rows(
            "SELECT title,description,published_at,availability,"
            "json_extract(data_json,'$.data.server_detail.buyer.isPaymentMethodVerified') "
            "FROM jobs WHERE job_id='~01'"
        )[0]
        self.assertEqual(row, ("Job", "Description", "2026-12-05T10:00:00Z", "available", 1))

    def test_journal_adds_a_snapshot_only_when_the_page_changes(self):
        self.save(JOB, job_body(applicants=0), "2026-12-05T10:00:00+00:00", "detail")
        self.save(JOB, job_body(applicants=0), "2026-12-05T11:00:00+00:00", "detail")
        self.save(JOB, job_body(applicants=5), "2026-12-05T12:00:00+00:00", "detail")
        self.assertEqual(
            self.rows("SELECT observed_at,last_seen_at FROM job_snapshots ORDER BY observed_at"),
            [
                ("2026-12-05T10:00:00+00:00", "2026-12-05T11:00:00+00:00"),
                ("2026-12-05T12:00:00+00:00", "2026-12-05T12:00:00+00:00"),
            ],
        )

    def test_closed_job_keeps_its_data_and_says_it_is_gone(self):
        self.save(JOB, job_body(), "2026-12-05T10:00:00+00:00", "detail")
        self.save(JOB, GONE, "2026-12-06T10:00:00+00:00", "detail")
        self.assertEqual(
            self.rows("SELECT title,availability FROM jobs"), [("Job", "no_longer_available")]
        )

    def test_replay_fills_the_database_from_a_queue_archive_offline(self):
        archive = self.folder / "queue.sqlite"
        db = sqlite3.connect(archive)
        db.executescript(
            "CREATE TABLE tasks(id INTEGER PRIMARY KEY, url TEXT, kind TEXT);"
            "CREATE TABLE responses(task_id INTEGER PRIMARY KEY, fetched_at REAL,"
            " status_code INTEGER, sha256 TEXT, body BLOB);"
        )
        pages = [
            (SEARCH, "listing", 1000.0, search_body(["~01"]), 200),
            (JOB, "detail", 1001.0, job_body(), 200),
            (JOB, "detail", 1002.0, b"<html>broken</html>", 200),
            (JOB, "detail", 1003.0, b"error", 403),
        ]
        for number, (url, kind, at, body, status) in enumerate(pages, 1):
            db.execute("INSERT INTO tasks VALUES(?,?,?)", (number, url, kind))
            db.execute("INSERT INTO responses VALUES(?,?,?,?,?)", (number, at, status, "", body))
        db.commit()
        db.close()
        target = self.folder / "replayed.sqlite"
        result = replay.replay(replay.pages(archive), target)
        self.assertEqual(result["saved"], {"search": 1, "job": 1})
        self.assertEqual(result["failed"], {"job": 1})
        self.assertEqual(result["errors"][0]["task_id"], 3)
        self.database = target
        self.assertEqual(self.rows("SELECT count(*) FROM job_snapshots"), [(1,)])

    def test_watch_writes_each_committed_page_to_v2_and_counts_failures(self):
        from fl_curiosity.runner import Acquisition
        from fl_curiosity.store import Store
        from fl_curiosity.upwork.watch import Watch

        store = Store(self.folder / "orders.sqlite")
        self.addCleanup(store.close)
        target = self.folder / "live.sqlite"
        watch = Watch(store, results=target)
        role, task = watch.choose(0)
        acquired = Acquisition()
        acquired.body, acquired.status = search_body(["~01"]), 200
        acquired.page = parser.parse(acquired.body, task["url"], "listing")
        watch.accept(role, task, acquired)
        self.database = target
        self.assertEqual(self.rows("SELECT job_id FROM jobs"), [("~01",)])
        self.assertEqual(watch.result()["results_errors"], 0)
        detail = store.db.execute(
            "SELECT * FROM tasks WHERE kind='detail' AND url=?", (JOB,)
        ).fetchone()
        self.assertIsNotNone(detail)
        claimed = store.claim(detail["run_id"], "test", task_id=detail["id"])
        broken = Acquisition()
        broken.body, broken.status = b"<html>not a job</html>", 200
        broken.page = parser.parse(job_body(), JOB, "detail")
        watch.accept("detail", claimed, broken)
        self.assertEqual(watch.result()["results_errors"], 1)
        self.assertEqual(watch.result()["last_results_error"]["kind"], "job")

    def test_kinds_and_db_stay_offline_and_registered(self):
        import ast

        from fl_curiosity.tests.paths import REPO_ROOT
        from fl_curiosity.upwork.kinds import BY_KIND

        forbidden = ("transport", "network", "gateway", "store", "watch", "details", "http")
        for folder in ("kinds", "db"):
            for path in (REPO_ROOT / "upwork" / folder).glob("*.py"):
                tree = ast.parse(path.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom) and node.module:
                        last = node.module.split(".")[-1]
                        self.assertNotIn(last, forbidden, f"{path.name} imports {node.module}")
                if folder == "kinds" and path.stem != "__init__":
                    self.assertIn(path.stem, BY_KIND, f"{path.name} is not registered")

    def test_other_versions_are_refused(self):
        other = self.folder / "other.sqlite"
        db = sqlite3.connect(other)
        db.execute("CREATE TABLE x(y)")
        db.commit()
        db.close()
        with self.assertRaises(ValueError):
            prepare(other)


if __name__ == "__main__":
    unittest.main()
