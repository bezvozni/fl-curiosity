from pathlib import Path
from contextlib import closing
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from fl_curiosity import freelancehunt
from fl_curiosity.model import Page, ParseError, Record, Request, validate_url
from fl_curiosity.runner import collect
from fl_curiosity.store import LostClaim, Store
from fl_curiosity.gateway import HTTPFailure
from fl_curiosity.tests.fake import site
from fl_curiosity.tests.paths import CORE_FIXTURES, STATE_TESTS


class CoreTests(unittest.TestCase):
    def setUp(self):
        root = STATE_TESTS
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.path = Path(self.tmp.name) / "test.sqlite"
        self.store = Store(self.path)
        self.source = freelancehunt.start_url()

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def task(self):
        run = self.store.start("freelancehunt", self.source)
        return run, self.store.claim(run, "worker")

    def test_real_freelancehunt_response_and_repeat_no_duplicates(self):
        fixture = CORE_FIXTURES / "fh-listing.json"
        body = fixture.read_bytes()
        page = freelancehunt.parse(body, self.source)
        self.assertEqual(50, len(page.records))
        self.assertEqual("1665781", page.records[0].id)
        self.assertEqual(1, len(page.followups))
        for _ in range(2):
            run, task = self.task()
            self.store.finish(task, page, body, follow=False)
            self.assertEqual("complete", self.store.summary(run)["status"])
        self.assertEqual(50, self.store.db.execute("SELECT COUNT(*) FROM records").fetchone()[0])
        self.assertEqual(
            100, self.store.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        )

    def test_rollback_records_response_and_completion_together(self):
        run, task = self.task()
        records = [
            Record("1", "project", "valid", self.source),
            Record("2", "project", "", self.source),
        ]
        with self.assertRaises(ParseError):
            self.store.finish(task, Page(records, []), b"body")
        self.assertEqual(0, self.store.db.execute("SELECT COUNT(*) FROM records").fetchone()[0])
        self.assertEqual(0, self.store.db.execute("SELECT COUNT(*) FROM responses").fetchone()[0])
        self.assertEqual("running", self.store.db.execute("SELECT status FROM tasks").fetchone()[0])

    def test_restart_returns_running_tasks_at_once_and_old_worker_cannot_commit(self):
        run = self.store.start("freelancehunt", self.source)
        old = self.store.claim(run, "dead")
        # A running task never expires on its own; only the next start returns it.
        self.assertIsNone(self.store.claim(run, "new", now=time.time() + 10**6))
        self.store.reset_running([run])
        task = self.store.claim(run, "new")
        self.assertEqual(old["id"], task["id"])
        with self.assertRaises(LostClaim):
            self.store.finish(old, Page([], []), b"")
        self.store.finish(task, Page([], []), b"")
        self.assertEqual("complete", self.store.summary(run)["status"])

    def test_collect_takes_a_killed_runs_task_without_waiting(self):
        run = self.store.start("freelancehunt", self.source)
        self.store.claim(run, "killed")

        class Transport:
            solves = 0

            def get(self, url):
                return b"page", 200, url

        class Adapter:
            NAME = "freelancehunt"
            DOMAINS = freelancehunt.DOMAINS

            @staticmethod
            def parse(body, url, kind):
                return Page([], [])

        started = time.monotonic()
        collect(self.store, Adapter, site(Transport()), source_url=self.source, run_id=run)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual("complete", self.store.summary(run)["status"])

    def test_any_failure_is_given_up_after_the_last_pause(self):
        from fl_curiosity.store import RETRY_PAUSES

        run, task = self.task()
        for attempt in range(1, len(RETRY_PAUSES) + 2):
            self.assertEqual(attempt, task["attempts"])
            self.store.fail(
                task, "upwork_unknown_layout", body=b"<html>new</html>", status_code=200
            )
            row = self.store.db.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
            if attempt <= len(RETRY_PAUSES):
                self.assertEqual("pending", row["status"])
                task = self.store.claim(run, "other", now=row["ready_at"])
        self.assertEqual(("failed", "upwork_unknown_layout"), (row["status"], row["error"]))
        self.assertIsNone(self.store.claim(run, "other", now=time.time() + 10**7))

    def test_failure_waits_for_one_retry_rule_and_only_gone_is_final(self):
        from fl_curiosity.store import RETRY_PAUSES, retry_pause

        self.assertEqual([60, 300, 1800, 7200, 86400, 86400], [retry_pause(n) for n in range(1, 7)])
        run, task = self.task()
        before = time.time()
        self.store.fail(task, "challenge", body=b"blocked", status_code=403)
        row = self.store.db.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
        self.assertEqual(("pending", "challenge"), (row["status"], row["error"]))
        self.assertGreaterEqual(row["ready_at"], before + RETRY_PAUSES[0])
        self.assertEqual("pending", self.store.summary(run)["status"])
        self.assertIsNone(self.store.claim(run, "other"))
        retry = self.store.claim(run, "other", now=row["ready_at"])
        self.assertEqual(2, retry["attempts"])
        self.store.fail(retry, "HTTP 404", status_code=404)
        self.assertEqual(
            "failed",
            self.store.db.execute("SELECT status FROM tasks WHERE id=?", (task["id"],)).fetchone()[
                0
            ],
        )
        self.assertEqual("complete", self.store.summary(run)["status"])
        self.store.start("freelancehunt", self.source, run_id=run, retry_failed=True)
        self.assertIsNotNone(self.store.claim(run, "again"))

    def test_cross_platform_id_collision_and_detail_preserved(self):
        for platform in ("freelancehunt", "upwork"):
            run = self.store.start(platform, self.source)
            task = self.store.claim(run, platform)
            with self.store.db:
                self.store.db.execute("UPDATE tasks SET kind='detail' WHERE id=?", (task["id"],))
            self.store.finish(
                task,
                Page([Record("1", "project", "title", self.source, "full detail")], []),
                b"detail",
            )
        run, task = self.task()
        self.store.finish(
            task, Page([Record("1", "project", "new title", self.source, "short")], []), b"card"
        )
        self.assertEqual(2, self.store.db.execute("SELECT COUNT(*) FROM records").fetchone()[0])
        self.assertEqual(
            "full detail",
            self.store.db.execute(
                "SELECT description FROM records WHERE platform='freelancehunt'"
            ).fetchone()[0],
        )

    def test_resume_existing_frontier(self):
        run, task = self.task()
        next_url = self.source + "&page[number]=2"
        self.store.finish(task, Page([], [Request(next_url)]), b"page1")
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(run, self.store.start("freelancehunt", self.source))
        task = self.store.claim(run, "resumed")
        self.assertEqual(next_url, task["url"])

    def test_pagination_loop_rolls_back(self):
        run, task = self.task()
        with self.assertRaises(ParseError):
            self.store.finish(task, Page([], [Request(self.source)]), b"loop")
        self.assertEqual(0, self.store.db.execute("SELECT COUNT(*) FROM responses").fetchone()[0])

    def test_refuse_existing_foreign_database(self):
        path = Path(self.tmp.name) / "foreign.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE valuable(value)")
        with self.assertRaises(ValueError):
            Store(path)
        with closing(sqlite3.connect(path)) as db:
            self.assertIsNone(
                db.execute(
                    "SELECT name FROM sqlite_master WHERE name='collector_schema'"
                ).fetchone()
            )

    def test_reject_error_json_bad_resource_and_unsafe_next(self):
        for body in (
            b'{"errors":[]}',
            b'{"data":[{}]}',
            b'{"data":[],"links":{"next":"https://evil.test/v2/projects"}}',
        ):
            with self.assertRaises(ParseError):
                freelancehunt.parse(body, self.source)

    def test_urls_no_external_or_credentials(self):
        for url in (
            "http://api.freelancehunt.com/v2/projects",
            "https://api.freelancehunt.com.evil.test/",
            "https://user:password@api.freelancehunt.com/v2/projects",
            "https://api.freelancehunt.com:444/",
        ):
            with self.assertRaises(ParseError):
                validate_url(url, freelancehunt.DOMAINS)

    def test_runner_block_preserves_body_and_waits_for_retry(self):
        class Transport:
            def get(self, url):
                raise HTTPFailure("HTTP 403", body=b"challenge", status_code=403)

        result = collect(self.store, freelancehunt, site(Transport()))
        self.assertEqual("pending", result["status"])
        self.assertEqual(1, result["requests_this_invocation"])
        self.assertEqual(
            b"challenge", self.store.db.execute("SELECT body FROM responses").fetchone()[0]
        )

    def test_failed_detail_does_not_stop_other_tasks(self):
        class Adapter:
            NAME = "test"
            DOMAINS = freelancehunt.DOMAINS

            @staticmethod
            def start_url(query):
                return freelancehunt.start_url()

            @staticmethod
            def parse(body, url, kind):
                if kind == "listing":
                    return Page(
                        [],
                        [
                            Request(url + "&item=removed", "detail"),
                            Request(url + "&item=valid", "detail"),
                        ],
                    )
                return Page([Record("1", "project", "Valid", url)], [])

        class Transport:
            def get(self, url):
                if url.endswith("removed"):
                    raise HTTPFailure("HTTP 404", status_code=404)
                return b"body", 200, url

        result = collect(self.store, Adapter, site(Transport()), max_requests=3)
        self.assertEqual({"done": 2, "failed": 1}, result["tasks"])
        self.assertEqual(1, result["records"])

    def test_discovery_run_is_independent_from_detail_backlog(self):
        full = self.store.start("freelancehunt", self.source, scope="full")
        discovery = self.store.start("freelancehunt", self.source, scope="discovery")
        self.assertNotEqual(full, discovery)
        self.assertEqual(
            discovery, self.store.start("freelancehunt", self.source, scope="discovery")
        )

    def test_listing_frontier_claimed_before_details(self):
        run, task = self.task()
        self.store.finish(
            task,
            Page(
                [],
                [
                    Request(self.source + "&id=1", "detail"),
                    Request(self.source + "&page[number]=2"),
                ],
            ),
            b"body",
        )
        self.assertEqual("listing", self.store.claim(run, "next")["kind"])

    def test_latest_monitor_rechecks_first_page_without_advancing_old_queue(self):
        from contextlib import redirect_stdout
        import io
        from types import SimpleNamespace
        from fl_curiosity.__main__ import main

        source = "https://www.upwork.com/nx/search/jobs/?sort=recency&page=1"
        next_page = source.replace("page=1", "page=2")
        for latest in (False, True):
            with self.subTest(latest=latest):
                calls = []

                class Transport:
                    solves = 0

                    def __init__(self, *args, **kwargs):
                        pass

                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        pass

                    def get(self, url):
                        calls.append(url)
                        return str(len(calls)).encode(), 200, url

                def parse(body, url, kind):
                    return Page(
                        [Record(body.decode(), "job", "Fresh job", source)],
                        [Request(next_page)] if url == source else [],
                    )

                adapter = SimpleNamespace(
                    NAME="upwork",
                    DOMAINS=("www.upwork.com",),
                    start_url=lambda query: source,
                    parse=parse,
                    get=site(Transport()),
                )
                database = Path(self.tmp.name) / ("latest.sqlite" if latest else "ordinary.sqlite")
                arguments = [
                    "--db",
                    str(database),
                    "monitor",
                    "upwork",
                    "--cycles",
                    "2",
                    "--interval",
                    "30",
                    "--max-requests",
                    "1",
                ] + (["--latest-only"] if latest else [])
                with (
                    patch("fl_curiosity.__main__.time.monotonic", side_effect=[0, 31]),
                    patch("fl_curiosity.__main__.importlib.import_module", return_value=adapter),
                    redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(0, main(arguments))
                self.assertEqual([source, source if latest else next_page], calls)
                with closing(sqlite3.connect(database)) as db:
                    self.assertEqual(
                        2 if latest else 1, db.execute("SELECT count(*) FROM runs").fetchone()[0]
                    )
                    self.assertEqual(2, db.execute("SELECT count(*) FROM records").fetchone()[0])
                    self.assertEqual(
                        0,
                        db.execute("SELECT count(*) FROM tasks WHERE status!='done'").fetchone()[0],
                    )

    def test_latest_monitor_retries_every_challenge_outcome(self):
        from contextlib import redirect_stdout
        import io
        from types import SimpleNamespace
        from fl_curiosity.__main__ import main

        source = "https://www.upwork.com/nx/search/jobs/?sort=recency&page=1"
        outcomes = (
            ("Browser challenge", True),
            ("HTTP 403", True),
        )
        for index, (error, retry) in enumerate(outcomes):
            with self.subTest(error=error):
                calls = []

                class Transport:
                    solves = 0

                    def __init__(self, *args, **kwargs):
                        pass

                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        pass

                    def get(self, url):
                        calls.append(url)
                        if len(calls) == 1:
                            raise HTTPFailure(error)
                        return b"ok", 200, url

                adapter = SimpleNamespace(
                    NAME="upwork",
                    DOMAINS=("www.upwork.com",),
                    start_url=lambda query: source,
                    parse=lambda *args: Page([Record("1", "job", "New job", source)], []),
                    get=site(Transport()),
                )
                with (
                    patch("fl_curiosity.__main__.time.monotonic", side_effect=[0, 31]),
                    patch("fl_curiosity.__main__.importlib.import_module", return_value=adapter),
                    redirect_stdout(io.StringIO()),
                ):
                    result = main(
                        [
                            "--db",
                            str(Path(self.tmp.name) / f"challenge-{index}.sqlite"),
                            "monitor",
                            "upwork",
                            "--latest-only",
                            "--retry-failed",
                            "--cycles",
                            "2",
                            "--interval",
                            "30",
                            "--max-requests",
                            "1",
                        ]
                    )
                self.assertEqual(0 if retry else 2, result)
                self.assertEqual(2 if retry else 1, len(calls))


if __name__ == "__main__":
    unittest.main()
