"""Durability, dependency scheduling, pacing and isolation for the FH watch."""

from contextlib import closing, contextmanager, nullcontext
from copy import deepcopy
from datetime import datetime, timezone
import base64
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fl_curiosity.tests.paths import FREELANCEHUNT_FIXTURES, TMP_DIR
from fl_curiosity.artifacts import run_lock
from fl_curiosity.model import Page
from fl_curiosity.gateway import GatewayBusy, HTTPFailure


from fl_curiosity.freelancehunt import parser
from fl_curiosity.freelancehunt.kinds.project import parse_project
from fl_curiosity.freelancehunt.internals.pool import shot_pool
from fl_curiosity.freelancehunt.db.core import JOURNAL_ROWS
from fl_curiosity.tests.freelancehunt.test_http import Site, fetch_session, response
from fl_curiosity.tests.fake import site
from fl_curiosity.freelancehunt.internals.failures import failure_info
from fl_curiosity.freelancehunt.kinds import capture_complete
from fl_curiosity.freelancehunt.urls import public_url
from fl_curiosity.freelancehunt.internals.watch import run
from fl_curiosity.freelancehunt.internals.jobs import WatchStore
from fl_curiosity.freelancehunt.kinds import children
from fl_curiosity.freelancehunt.urls import entity

DATA = FREELANCEHUNT_FIXTURES / "data"


def project():
    return parse_project(
        json.loads((DATA / "project-category-raw.json").read_text(encoding="utf-8"))
    )


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name) / "watch"
        self.database = Path(self.temp.name) / "entities.sqlite"
        self.queue = WatchStore(self.folder, self.database)
        self.addCleanup(self.queue.close)

    def seed(self, url):
        return self.queue.store.start(
            parser.NAME, entity(url)[2], kind="detail", scope="detail", fresh=True
        )

    def test_fresh_project_dependencies_precede_old_profile_backfill(self):
        old = "https://freelancehunt.com/freelancer/older_backfill.html"
        self.seed(old)
        data = project()
        self.seed(data["url"])
        job = self.queue.next_job()
        self.assertEqual(job["kind"], "project")
        self.queue.finish_entity(job, data)
        for _ in range(2):
            dependent = self.queue.next_job()
            if dependent["kind"] == "freelancer":
                break
        self.assertEqual(dependent["kind"], "freelancer")
        self.assertIn(dependent["target"], children("project", data))
        self.assertNotEqual(dependent["target"], old)
        untouched = self.queue.store.db.execute(
            "SELECT status,attempts FROM tasks WHERE url=?", (old,)
        ).fetchone()
        self.assertEqual(tuple(untouched), ("pending", 0))

    def failed_profile(self, url="https://freelancehunt.com/freelancer/repair_me.html"):
        self.seed(url)
        task = self.queue.next_job()["task"]
        self.queue.fail(task, {"reason": "watch_schema"})
        return dict(
            self.queue.store.db.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
        )

    def interrupted_profile(self):
        data = json.loads((DATA / "freelancer-data.json").read_text(encoding="utf-8"))
        self.seed(data["url"])
        task = self.queue.next_job()["task"]
        self.queue.fail(task, {"reason": "watch_interrupted"})
        return dict(
            self.queue.store.db.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
        )

    def test_dependency_priority_survives_restart_and_does_not_admit_unknown_tasks(self):
        old = "https://freelancehunt.com/freelancer/old_waiting.html"
        newer = "https://freelancehunt.com/freelancer/new_dependency.html"
        self.seed(old)
        self.seed(newer)
        self.queue.prioritize([newer])
        self.queue.close()
        self.queue = WatchStore(self.folder, self.database)
        self.addCleanup(self.queue.close)
        job = self.queue.next_job()
        self.assertEqual(job["target"], newer)
        self.queue.fail(job["task"], {"reason": "watch_payment_unknown"})
        self.assertEqual(self.queue.next_job()["target"], old)

    def test_successful_dependency_save_clears_priority(self):
        data = json.loads((DATA / "freelancer-data.json").read_text(encoding="utf-8"))
        url = entity(data["url"])[2]
        self.seed(url)
        self.queue.prioritize([url], focus=True)
        self.queue.finish_entity(self.queue.next_job(), data)
        self.assertIsNone(
            self.queue.store.db.execute(
                "SELECT 1 FROM fh_watch_priority WHERE url=?", (url,)
            ).fetchone()
        )
        self.assertIsNone(
            self.queue.store.db.execute(
                "SELECT 1 FROM fh_watch_focus WHERE url=?", (url,)
            ).fetchone()
        )

    def test_deferred_priority_rotates_behind_untried_ready_profiles(self):
        for focus in (False, True):
            with self.subTest(focus=focus), tempfile.TemporaryDirectory() as temp:
                folder = Path(temp)
                with closing(WatchStore(folder / "queue", folder / "native.sqlite")) as queue:
                    urls = [
                        "https://freelancehunt.com/freelancer/" + name + ".html"
                        for name in ("deferred_first", "untried_second")
                    ]
                    for url in urls:
                        queue.store.start(
                            parser.NAME, url, fresh=True, kind="detail", scope="detail"
                        )
                    queue.prioritize(urls, focus=focus)
                    first = queue.next_job()
                    self.assertEqual(first["target"], urls[0])
                    queue.fail(first["task"], {"reason": "watch_maintenance", "retry_after": 30})
                    with queue.store.db:
                        queue.store.db.execute("UPDATE tasks SET ready_at=0")
                    self.assertEqual(queue.next_job()["target"], urls[1])

    def test_failed_api_poll_is_retried_before_another_poll(self):
        first = self.queue.discovery_task(60)
        self.queue.fail(first, {"reason": "watch_schema"})
        with self.queue.store.db:
            self.queue.store.db.execute("UPDATE runs SET started_at=started_at-61")
        self.assertIsNone(self.queue.discovery_task(60))

    def test_unexpected_failure_keeps_private_trace_without_exception_message(self):
        try:
            raise ValueError("private-proxy-password")
        except ValueError as error:
            failure = failure_info(error, self.folder)
        body = (self.folder / failure["body_path"]).read_bytes()
        diagnostic = json.loads(body)
        self.assertEqual(diagnostic["format"], "freelancehunt-failure-v1")
        self.assertEqual(diagnostic["exception_type"], "ValueError")
        self.assertEqual(diagnostic["frames"][-1]["function"], self._testMethodName)
        self.assertNotIn(b"private-proxy-password", body)
        self.assertEqual(failure["reason"], "watch_schema")
        self.seed(project()["url"])
        job = self.queue.next_job()
        self.queue.fail(job["task"], failure)
        row = self.queue.store.db.execute(
            "SELECT status,error FROM tasks WHERE id=?", (job["task"]["id"],)
        ).fetchone()
        self.assertEqual(tuple(row), ("pending", "watch_schema"))

    def test_crash_recovery_retries_uncaptured_calls(self):
        source = self.queue.discovery_task(60)
        self.seed(project()["url"])
        detail = self.queue.next_job()["task"]
        self.queue.recover()
        for task in (source, detail):
            row = self.queue.store.db.execute(
                "SELECT status,error FROM tasks WHERE id=?", (task["id"],)
            ).fetchone()
            self.assertEqual(tuple(row), ("pending", "watch_interrupted"))
        # ADR-0007: an interrupted page is simply taken again.
        self.assertEqual(detail["id"], self.queue.next_job()["task"]["id"])
        with self.queue.store.db:
            self.queue.store.db.execute("UPDATE runs SET started_at=0")
        again = self.queue.discovery_task(60)
        self.assertEqual(again["id"], source["id"])
        self.assertEqual(again["attempts"], 2)

    def test_actual_api_source_seeds_html_jobs_without_confusing_sources_and_details(self):
        body = (FREELANCEHUNT_FIXTURES / "api-samples/projects_list_192.json").read_bytes()
        task = self.queue.discovery_task(60)
        page = parser.parse(body, task["url"])
        self.queue.finish_discovery(task, body, 200, task["url"])
        rows = self.queue.store.db.execute("SELECT url FROM tasks WHERE kind='detail'").fetchall()
        self.assertEqual(len(rows), len(page.records))
        self.assertTrue(all(entity(row[0])[0] == "project" for row in rows))
        self.assertEqual(self.queue.snapshot()["entities"], {})
        self.assertEqual(
            self.queue.store.db.execute(
                "SELECT body FROM responses WHERE task_id=?", (task["id"],)
            ).fetchone()[0],
            body,
        )

    def test_native_project_saver_and_dependency_queue_recover_after_commit_gap_without_network(
        self,
    ):
        data = project()
        data["observed_at"] = datetime.now(timezone.utc).isoformat()
        self.seed(data["url"])
        job = self.queue.next_job()
        original = self.queue.store.finish
        with patch.object(
            self.queue.store, "finish", side_effect=RuntimeError("queue write failed")
        ):
            with self.assertRaises(RuntimeError):
                self.queue.finish_entity(job, data)
        with closing(sqlite3.connect(self.database)) as db:
            count = db.execute(JOURNAL_ROWS).fetchone()[0]
        self.queue.recover()
        recovered = self.queue.next_job()
        self.assertEqual(recovered["task"]["id"], job["task"]["id"])
        self.queue.finish_entity(recovered)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute(JOURNAL_ROWS).fetchone()[0], count)
            self.assertEqual(db.execute("SELECT count(*) FROM bids").fetchone()[0], 9)
        urls = {
            row[0]
            for row in self.queue.store.db.execute("SELECT url FROM tasks WHERE status='pending'")
        }
        self.assertEqual(urls, set(children("project", data)))
        self.assertEqual(self.queue.snapshot()["entities"], {"project": 1})
        self.assertFalse(self.queue.wanted(entity(data["url"])[2]))

    def test_raw_document_keeps_exact_bom_bytes_for_offline_reparse(self):
        raw = json.loads((DATA / "project-category-raw.json").read_text(encoding="utf-8"))
        body = b"\xef\xbb\xbf" + raw["html"].encode("utf-8")
        with fetch_session(Site({raw["url"]: response(body)})) as fetch:
            capture = fetch(raw["url"])
        self.assertEqual(base64.b64decode(capture["body_b64"]), body)
        self.assertEqual(parse_project(capture)["project_id"], 1657908)

    def test_unsolved_challenge_and_rate_limit_are_retried_after_a_pause(self):
        failed = []
        for text, status, url in (
            ("Browser challenge", 403, project()["url"]),
            ("HTTP 429", 429, "https://freelancehunt.com/employer/rate_limited.html"),
        ):
            failure = failure_info(HTTPFailure(text, status_code=status), self.folder)
            self.seed(url)
            job = self.queue.next_job()
            self.queue.fail(job["task"], failure)
            failed.append(job["task"]["id"])
        self.assertIsNone(self.queue.next_job())
        with self.queue.store.db:
            self.queue.store.db.execute("UPDATE tasks SET ready_at=0")
        retried = {self.queue.next_job()["task"]["id"], self.queue.next_job()["task"]["id"]}
        self.assertEqual(set(failed), retried)

    def test_network_and_target_cooldown_preserve_attempts_and_cannot_retry_early(self):
        self.seed(project()["url"])
        job = self.queue.next_job()
        self.queue.fail(
            job["task"], failure_info(HTTPFailure("HTTP 403", status_code=403), self.folder)
        )
        self.assertIsNone(self.queue.next_job())
        self.queue.store.db.execute("UPDATE tasks SET ready_at=0")
        self.queue.store.db.commit()
        retried = self.queue.next_job()
        self.assertEqual(retried["task"]["id"], job["task"]["id"])
        self.assertEqual(retried["task"]["attempts"], 2)

    def test_maintenance_keeps_only_a_fixed_cause_code(self):
        for error, cause in (
            (GatewayBusy("pool_busy"), "pool_busy"),
            (GatewayBusy("request_failed:Timeout"), "request_failed"),
            (GatewayBusy("free text, maybe private"), "unknown_GatewayBusy"),
            (GatewayBusy(None), "unknown_GatewayBusy"),
        ):
            with self.subTest(cause=cause):
                failure = failure_info(error, self.folder)
                self.assertEqual(failure["reason"], "watch_maintenance")
                self.assertEqual(failure["maintenance_cause"], cause)

    def test_known_maintenance_returns_claim_without_burning_an_attempt(self):
        self.seed(project()["url"])
        job = self.queue.next_job()
        self.queue.fail(job["task"], {"reason": "watch_maintenance", "retry_after": 30})
        row = self.queue.store.db.execute(
            "SELECT status,attempts,owner,ready_at,error FROM tasks WHERE id=?",
            (job["task"]["id"],),
        ).fetchone()
        self.assertEqual(tuple(row[:3]), ("pending", 0, None))
        self.assertGreater(row[3], time.time())
        self.assertIsNone(row[4])

    def test_source_refresh_does_not_postpone_project_bid_refresh(self):
        data = project()
        data["observed_at"] = "2026-01-01T00:00:00Z"
        self.seed(data["url"])
        self.queue.finish_entity(self.queue.next_job(), data)
        self.queue.store.db.execute("UPDATE records SET last_seen_at=?", (time.time(),))
        self.queue.store.db.commit()
        self.assertTrue(self.queue.wanted(data["url"]))

    def test_projects_outside_recent_feed_are_refreshed_without_duplicate_jobs(self):
        data = project()
        data["observed_at"] = "2026-01-01T00:00:00Z"
        self.seed(data["url"])
        self.queue.finish_entity(self.queue.next_job(), data)
        self.queue.store.db.execute("UPDATE tasks SET ready_at=0 WHERE status='done'")
        self.queue.store.db.commit()
        self.queue.refresh_due()
        self.queue.refresh_due()
        rows = self.queue.store.db.execute(
            "SELECT status FROM tasks WHERE url=?", (entity(data["url"])[2],)
        ).fetchall()
        self.assertCountEqual([row[0] for row in rows], ["done", "pending"])

    def test_each_entity_gets_a_turn_despite_a_project_catalogue_backlog(self):
        source = self.queue.store.start(parser.NAME, parser.start_url(), fresh=True)
        source_task = self.queue.store.claim(source, "source")
        from fl_curiosity.model import Request

        urls = [f"https://freelancehunt.com/project/test/{i}.html" for i in range(1, 21)]
        profiles = [
            "https://freelancehunt.com/employer/test.html",
            "https://freelancehunt.com/freelancer/test.html",
            "https://freelancehunt.com/showcase/work/test/123.html",
        ]
        self.queue.store.finish(
            source_task, Page([], [Request(url, "detail") for url in urls + profiles]), b"source"
        )
        jobs = [self.queue.next_job() for _ in range(4)]
        self.assertEqual(
            [job["kind"] for job in jobs], ["project", "employer", "freelancer", "showcase"]
        )
        self.assertEqual(len({job["task"]["id"] for job in jobs}), 4)

    def test_new_source_project_does_not_wait_behind_old_portfolio_or_catalogue(self):
        self.seed("https://freelancehunt.com/project/old/1.html")
        newest = "https://freelancehunt.com/project/new/2.html"
        source = self.queue.store.start(parser.NAME, parser.start_url(), fresh=True)
        task = self.queue.store.claim(source, "source")
        from fl_curiosity.model import Request

        self.queue.store.finish(task, Page([], [Request(newest, "detail")]), b"source")
        self.assertEqual(self.queue.next_job()["target"], newest)

    def test_exact_claim_cannot_take_a_different_task_run_kind_or_owner(self):
        first = self.seed("https://freelancehunt.com/project/first/1.html")
        second = self.seed("https://freelancehunt.com/project/second/2.html")
        selected = self.queue.store.db.execute(
            "SELECT id FROM tasks WHERE run_id=?", (second,)
        ).fetchone()[0]
        self.assertIsNone(self.queue.store.claim(first, "one", task_id=selected))
        self.assertIsNone(
            self.queue.store.claim(second, "one", task_id=selected, kinds=("listing",))
        )
        task = self.queue.store.claim(second, "one", task_id=selected, kinds=("detail",))
        self.assertEqual(task["id"], selected)
        self.assertIsNone(self.queue.store.claim(second, "two", task_id=selected))
        with self.assertRaises(ValueError):
            self.queue.store.claim(first, "one", task_id=True)

    def test_final_post_deadline_observation_stops_refresh_but_unknown_deadline_does_not(self):
        data = project()
        data["observed_at"] = "2026-11-01T00:00:00Z"
        self.seed(data["url"])
        self.queue.finish_entity(self.queue.next_job(), data)
        self.assertTrue(
            self.queue.captured_after_deadline(str(data["project_id"]), "2026-10-31T00:00:00Z")
        )
        self.assertFalse(self.queue.captured_after_deadline(str(data["project_id"]), "unknown"))
        self.assertFalse(self.queue.captured_after_deadline(str(data["project_id"]), None))
        self.assertFalse(
            self.queue.captured_after_deadline(str(data["project_id"]), "2026-12-01T00:00:00Z")
        )

    def test_entity_validators_reject_foreign_urls_and_keep_native_identity(self):
        for bad in (
            "https://evil.test/project/test/1.html",
            "http://freelancehunt.com/employer/test.html",
        ):
            with self.assertRaises(ValueError):
                entity(bad)
        self.assertEqual(
            entity("https://freelancehunt.com/ua/freelancer/test.html?x=1"),
            ("freelancer", "test", "https://freelancehunt.com/freelancer/test.html"),
        )

    def test_public_projection_and_completeness_do_not_invent_missing_data(self):
        self.assertEqual(
            public_url(
                "https://api.freelancehunt.com/v2/projects?page[size]=50&token=SECRET#private"
            ),
            "https://api.freelancehunt.com/v2/projects?page%5Bsize%5D=50",
        )
        self.assertIsNone(public_url("https://user:password@api.freelancehunt.com/v2/projects"))
        self.assertIsNone(public_url("https://evil.test/project/test/1.html"))
        self.assertFalse(capture_complete("project", {"load": None, "bids": {"complete": False}}))
        self.assertFalse(capture_complete("project", project()))

    def test_process_lock_prevents_second_controller(self):
        with run_lock(self.folder):
            with self.assertRaises(OSError):
                with run_lock(self.folder):
                    self.fail("second writer admitted")


class PoolLifecycleTests(unittest.TestCase):
    def run_with_status_fault(self, folder, winerror):
        from fl_curiosity.freelancehunt.internals import watch

        database = folder.parent / "native.sqlite"
        data = json.loads((DATA / "freelancer-data.json").read_text(encoding="utf-8"))
        with closing(WatchStore(folder, database)) as queue:
            queue.store.start(parser.NAME, entity(data["url"])[2], kind="detail", fresh=True)
        called = threading.Event()
        stopped, injected, clock = [False], [], [0.0]
        actual_write = watch.write_json

        class Source:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def get(self, url):
                called.set()
                return b'{"data": []}', 200, url

        @contextmanager
        def pool(**options):
            def collect(jobs):
                job = next(jobs)
                self.assertTrue(called.wait(3))
                clock[0] += 3
                options["on_tick"]()
                stopped[0] = True
                yield {"job": job, "data": data}

            yield collect

        def publish(path, value):
            if Path(path).name == "process.json" and value["in_flight"] and not injected:
                injected.append(value["in_flight"])
                error = OSError("status publication unavailable")
                error.winerror = winerror
                raise error
            actual_write(path, value)

        with (
            patch("fl_curiosity.freelancehunt.fetch.get", site(Source())),
            patch("fl_curiosity.freelancehunt.internals.watch.shot_pool", side_effect=pool),
            patch(
                "fl_curiosity.freelancehunt.internals.watch.telemetry.reporter", return_value=None
            ),
            patch(
                "fl_curiosity.freelancehunt.internals.watch.time.monotonic",
                side_effect=lambda: clock[0],
            ),
            patch("fl_curiosity.freelancehunt.internals.watch.write_json", side_effect=publish),
        ):
            state = run(folder=folder, database=database, stop_requested=lambda: stopped[0])
        self.assertEqual(len(injected), 1)
        return state, database

    def test_status_sharing_failure_preserves_accepted_profile_and_api_save(self):
        for winerror in (5, 32, 33):
            with self.subTest(winerror=winerror), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp) / "watch"
                state, database = self.run_with_status_fault(folder, winerror)
                self.assertFalse(state["fatal"])
                self.assertFalse(state["running"])
                self.assertEqual(state["entities"], {"freelancer": 1})
                with closing(sqlite3.connect(database)) as db:
                    self.assertEqual(
                        db.execute(
                            "SELECT count(*) FROM freelancers WHERE data_json IS NOT NULL"
                        ).fetchone()[0],
                        1,
                    )
                with closing(sqlite3.connect(folder / "queue.sqlite")) as db:
                    self.assertEqual(
                        db.execute(
                            "SELECT count(*) FROM tasks WHERE kind='listing' AND status='done'"
                        ).fetchone()[0],
                        1,
                    )
                    self.assertEqual(
                        db.execute(
                            "SELECT attempts FROM tasks WHERE kind='detail' AND status='done'"
                        ).fetchone()[0],
                        1,
                    )

    def test_status_disk_failure_is_not_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(OSError) as failure:
                self.run_with_status_fault(Path(tmp) / "watch", 112)
            self.assertEqual(failure.exception.winerror, 112)

    def test_api_failure_after_a_long_outage_waits_by_the_one_retry_rule(self):
        calls = []

        class Source:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def get(self, url):
                calls.append(url)
                raise TimeoutError()

        @contextmanager
        def pool(**options):
            def collect(jobs):
                for job in jobs:
                    if job is not None:
                        yield {"job": job, "failure": {"reason": "watch_stopped"}}

            yield collect

        area = TMP_DIR
        with tempfile.TemporaryDirectory(dir=area) as tmp:
            folder, database = Path(tmp) / "watch", Path(tmp) / "native.sqlite"
            queue = WatchStore(folder, database)
            queue.store.start(parser.NAME, parser.start_url())
            with queue.store.db:
                queue.store.db.execute("UPDATE tasks SET attempts=20")
            queue.close()
            with (
                patch("fl_curiosity.freelancehunt.fetch.get", site(Source())),
                patch("fl_curiosity.freelancehunt.internals.watch.shot_pool", side_effect=pool),
                patch(
                    "fl_curiosity.freelancehunt.internals.watch.telemetry.reporter",
                    return_value=None,
                ),
            ):
                state = run(
                    folder=folder, database=database, workers=1, stop_requested=lambda: bool(calls)
                )
            self.assertFalse(state["fatal"])
            with closing(sqlite3.connect(folder / "queue.sqlite")) as db:
                ready, attempts, error = db.execute(
                    "SELECT ready_at,attempts,error FROM tasks"
                ).fetchone()
            self.assertEqual(error, "watch_network")
            self.assertEqual(attempts, 21)
            self.assertGreater(ready, time.time() + 7200)
            self.assertLessEqual(ready, time.time() + 86400)

    def test_active_network_work_survives_wall_clock_jump_without_another_attempt(self):
        wall = [time.time()]
        release = threading.Event()
        stopped = [False]

        class Source:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def get(self, url):
                release.wait(3)
                return b'{"data": []}', 200, url

            def __exit__(self, *args):
                pass

        @contextmanager
        def pool(**options):
            def collect(jobs):
                job = next(jobs)
                wall[0] += 7200
                options["on_tick"]()
                release.set()
                stopped[0] = True
                yield {"job": job, "failure": {"reason": "watch_network", "retry_after": 60}}

            try:
                yield collect
            finally:
                release.set()

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "watch"
            database = Path(tmp) / "native.sqlite"
            queue = WatchStore(folder, database)
            queue.store.start(parser.NAME, entity(project()["url"])[2], kind="detail", fresh=True)
            queue.close()
            with (
                patch("fl_curiosity.freelancehunt.fetch.get", site(Source())),
                patch("fl_curiosity.freelancehunt.internals.watch.shot_pool", side_effect=pool),
                patch(
                    "fl_curiosity.freelancehunt.internals.watch.telemetry.reporter",
                    return_value=None,
                ),
                patch(
                    "fl_curiosity.freelancehunt.internals.watch.time.time",
                    side_effect=lambda: wall[0],
                ),
            ):
                state = run(
                    folder=folder, database=database, workers=1, stop_requested=lambda: stopped[0]
                )
            self.assertFalse(state["fatal"])
            with closing(sqlite3.connect(folder / "queue.sqlite")) as db:
                self.assertEqual(db.execute("SELECT max(attempts) FROM tasks").fetchone()[0], 1)

    def test_idle_snapshots_report_liveness_without_advancing_collection_steps(self):
        events = []

        class Publisher:
            def __getattr__(self, method):
                def record(*args, **values):
                    events.append((method, time.monotonic(), values))

                return record

        class Source:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def get(self, url):
                return b'{"data": []}', 200, url

        with tempfile.TemporaryDirectory() as tmp:
            started = time.monotonic()
            with (
                patch("fl_curiosity.freelancehunt.fetch.get", site(Source())),
                patch(
                    "fl_curiosity.freelancehunt.internals.watch.telemetry.reporter",
                    return_value=Publisher(),
                ),
            ):
                run(
                    folder=Path(tmp) / "watch",
                    database=Path(tmp) / "entities.sqlite",
                    workers=1,
                    stop_requested=lambda: time.monotonic() - started >= 2.5,
                )
        idle_steps = [
            item
            for item in events
            if item[0] == "step"
            and item[1] - started >= 1
            and item[2].get("fh_watch", {}).get("running") is True
        ]
        self.assertEqual(idle_steps, [])
        snapshots = [
            item
            for item in events
            if item[0] == "event" and item[2].get("fh_watch", {}).get("running") is True
        ]
        self.assertGreaterEqual(len(snapshots), 2)

    def test_dynamic_dependencies_use_ready_worker_while_another_job_is_slow(self):
        pending = [{"kind": "employer", "target": "slow"}, {"kind": "employer", "target": "fast"}]
        child_started, release = threading.Event(), threading.Event()
        finished = set()

        @contextmanager
        def session(**options):
            def collect(target, **kwargs):
                if target == "slow":
                    self.assertTrue(child_started.wait(2))
                if target == "child":
                    child_started.set()
                return target

            yield collect

        def jobs():
            while len(finished) < 3:
                yield pending.pop(0) if pending else None

        with patch("fl_curiosity.freelancehunt.internals.pool.shot_session", side_effect=session):
            with shot_pool(workers=2, on_tick=lambda: None) as collect:
                for event in collect(jobs()):
                    finished.add(event["data"])
                    if event["data"] == "fast":
                        pending.append({"kind": "employer", "target": "child"})
        self.assertEqual(finished, {"slow", "fast", "child"})

    def test_error_keeps_worker_session_and_preserves_status(self):
        opened = []

        @contextmanager
        def session(**options):
            opened.append(True)

            def collect(target, **kwargs):
                if target == "bad":
                    raise HTTPFailure("HTTP 403", status_code=403)
                return target

            yield collect

        with patch("fl_curiosity.freelancehunt.internals.pool.shot_session", side_effect=session):
            with shot_pool(
                workers=1,
                on_failure=lambda number, job, error: {"status": error.status_code},
            ) as collect:
                events = list(
                    collect(
                        [
                            {"kind": "employer", "target": "bad"},
                            {"kind": "employer", "target": "ok"},
                        ]
                    )
                )
        self.assertEqual(events[0]["failure"], {"status": 403})
        self.assertEqual(events[1]["data"], "ok")
        self.assertEqual(opened, [True])

    def test_watch_saves_all_native_entity_types_and_drains_on_stop(self):
        data = project()
        data["observed_at"] = datetime.now(timezone.utc).isoformat()
        url = entity(data["url"])[2]
        body = json.dumps(
            {
                "data": [
                    {
                        "id": data["project_id"],
                        "type": "project",
                        "attributes": {"name": data["title"]},
                        "links": {"self": {"web": url}},
                    }
                ]
            }
        ).encode()
        fetched = set()
        work = "https://freelancehunt.com/showcase/work/test/123.html"
        opened, closed = [], []

        class Source:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def get(self, url):
                return body, 200, url

        @contextmanager
        def session(**options):
            opened.append(threading.get_ident())

            def collect(target, *, kind=None, **kwargs):
                fetched.add(kind or "project")
                if kind is None:
                    return [deepcopy(data)]
                if kind == "showcase":
                    return {
                        "kind": kind,
                        "source_url": target,
                        "source_id": 123,
                        "title": "Test",
                        "observed_at": data["observed_at"],
                        "complete": False,
                        "access": "public",
                        "native_json": [],
                        "files": [],
                        "downloads": [],
                    }
                result = {
                    "url": target,
                    "name": "Test",
                    "observed_at": data["observed_at"],
                    "reviews": {"complete": True},
                }
                if kind == "freelancer":
                    result["portfolio"] = {
                        "items": [{"work_id": 123, "source_url": work}],
                        "complete": True,
                        "links_complete": True,
                    }
                return result

            try:
                yield collect
            finally:
                closed.append(threading.get_ident())

        with tempfile.TemporaryDirectory() as tmp:
            folder, database = Path(tmp) / "watch", Path(tmp) / "entities.sqlite"
            deadline = time.monotonic() + 8
            with (
                patch("fl_curiosity.freelancehunt.fetch.get", site(Source())),
                patch(
                    "fl_curiosity.freelancehunt.internals.pool.shot_session", side_effect=session
                ),
                patch(
                    "fl_curiosity.freelancehunt.internals.watch.telemetry.observe",
                    return_value=nullcontext(),
                ),
            ):
                state = run(
                    folder=folder,
                    database=database,
                    workers=4,
                    stop_requested=lambda: len(fetched) == 4 or time.monotonic() > deadline,
                )
            self.assertEqual(
                set(state["entities"]), {"project", "employer", "freelancer", "showcase"}
            )
            self.assertFalse(state["running"])
            self.assertFalse(state["fatal"])
            self.assertEqual(state["queue"].get("running", 0), 0)
            self.assertCountEqual(opened, closed)
            with closing(sqlite3.connect(database)) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM bids").fetchone()[0], 9)
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
