"""Semantic producer contract, without live collection or production events."""

from pathlib import Path
from contextlib import redirect_stdout
import importlib.util
import io
import json
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fl_curiosity import telemetry, upwork
from fl_curiosity.tests.core import test_telemetry
from fl_curiosity.runner import collect
from fl_curiosity.transport import HTTPFailure, HubTransport
from fl_curiosity.upwork.observations import public_page
from fl_curiosity.tests.paths import CORE_FIXTURES, TMP_DIR

Publisher = test_telemetry.Publisher
URL = "https://www.upwork.com/freelance-jobs/video-editing/"
BODY = CORE_FIXTURES / "upwork-public-category-20261120.html"


class UpworkTelemetryTests(unittest.TestCase):
    database = test_telemetry.TelemetryTests.database

    def run_page(self, body, *, url=URL, error=None):
        class Transport:
            @telemetry.http_request
            def get(self, url):
                if error:
                    raise error
                return body, 200, url

        publisher = Publisher()
        with self.database() as store, telemetry.observe("upwork", "fixture", publisher) as state:
            result = collect(
                store, upwork, Transport(), source_url=url, max_requests=1, details=False, pause=0
            )
            values = dict(state.values)
        return result, values, publisher

    def test_real_page_reports_public_context_and_confirmed_save(self):
        result, values, publisher = self.run_page(BODY.read_bytes())
        self.assertEqual(2, result["observed_records"])
        self.assertEqual(URL, values["page_context"]["public_url"])
        self.assertEqual("video-editing", values["page_context"]["category"])
        self.assertIsNone(values["page_context"]["keywords"])
        self.assertIsNone(values["page_context"]["page_number"])
        self.assertEqual(200, values["http_status"])
        self.assertEqual(2, values["last_save"]["records"])
        self.assertEqual(200, values["last_save"]["http_status"])
        self.assertEqual("~022123366118143842974", values["last_save"]["record_sample"][0]["id"])
        self.assertEqual("passed", values["check"]["outcome"])

    def test_http_failure_has_safe_reason_and_retained_context(self):
        error = HTTPFailure("HTTP 429", status_code=429, body=b"rate limited")
        result, values, publisher = self.run_page(None, error=error)
        self.assertEqual(1, values["task_errors"])
        self.assertEqual("http_429", values["last_errors"][-1]["reason"])
        self.assertEqual(URL, values["last_errors"][-1]["page_context"]["public_url"])
        self.assertEqual(429, values["http_status"])
        self.assertIsNotNone(values["last_errors"][-1]["at"])

    def test_public_projection_distinguishes_absent_empty_zero_and_removes_secrets(self):
        search = "https://www.upwork.com/nx/search/jobs/"
        self.assertIsNone(public_page(search)["keywords"])
        context = public_page(search + "?q=&page=0&per_page=0&sort=recency&token=PRIVATE#PRIVATE")
        self.assertEqual("", context["keywords"])
        self.assertEqual(0, context["page_number"])
        self.assertEqual(0, context["page_size"])
        self.assertNotIn("PRIVATE", json.dumps(context))
        self.assertEqual("video editing", public_page(search + "?q=video+editing")["keywords"])
        self.assertEqual("531", public_page(search + "?category2=531")["category"])
        # The actual monitor command uses subcategory2_uid, without any keyword.
        actual = public_page(search + "?subcategory2_uid=531&page=1&sort=recency")
        self.assertEqual({"subcategory2_uid": "531"}, actual["category_filters"])
        self.assertIsNone(actual["keywords"])
        self.assertIn("subcategory2_uid=531", actual["public_url"])
        self.assertIsNone(public_page(search + "?q=token%3DPRIVATE")["keywords"])
        for url in (
            "https://u:PRIVATE@www.upwork.com/jobs/~123",
            search + "?q=x&q=y",
            "https://www.upwork.com/account/PRIVATE",
            "https://evil.test/PRIVATE",
        ):
            self.assertNotIn("PRIVATE", json.dumps(public_page(url)))
        self.assertEqual(
            "https://www.upwork.com/jobs/~123",
            public_page("https://www.upwork.com/jobs/PRIVATE_~123?token=PRIVATE")["public_url"],
        )

    def test_actual_transport_reports_detector_literals_and_status_without_body(self):
        cases = (
            (
                403,
                b'<title>Just a moment...</title><div id="challenge-form">PRIVATE</div>',
                {},
                "browser_challenge",
            ),
            (200, b"PRIVATE", {"cf-mitigated": "challenge"}, "browser_challenge"),
            (403, b"PRIVATE", {}, "http_403"),
            (429, b"PRIVATE", {}, "http_429"),
        )
        for status, body, headers, reason in cases:
            with self.subTest(status=status, reason=reason):
                response = SimpleNamespace(
                    status_code=status,
                    headers=headers,
                    iter_content=lambda **kw: [body],
                    close=lambda: None,
                )
                transport = HubTransport(upwork.DOMAINS, hub=object())
                transport.http = SimpleNamespace(get=lambda *a, **kw: response, close=lambda: None)
                publisher = Publisher()
                with (
                    self.database() as store,
                    telemetry.observe("upwork", "fixture", publisher) as state,
                    patch.object(transport, "_open"),
                ):
                    collect(store, upwork, transport, source_url=URL, max_requests=1, pause=0)
                    error = state.values["last_errors"][-1]
                    self.assertEqual(reason, error["reason"])
                    self.assertEqual(status, error["http_status"])
                    if reason == "browser_challenge":
                        self.assertTrue(error["checks"][-1]["markers"])
                        self.assertEqual("failed", error["checks"][-1]["outcome"])
                self.assertNotIn("PRIVATE", json.dumps(publisher.calls))
                transport.close()

    def test_schema_failure_and_explicit_empty_have_different_results(self):
        search = upwork.start_url("video")
        result, values, _ = self.run_page(b"<main>PRIVATE unknown shell</main>", url=search)
        self.assertEqual("pending", result["status"])
        self.assertEqual("upwork_listing_contract_missing", values["last_errors"][-1]["reason"])
        self.assertIsNone(values["last_save"])
        result, values, _ = self.run_page(b'<main data-test="no-results"></main>', url=search)
        self.assertEqual("complete", result["status"])
        self.assertEqual(0, values["last_save"]["records"])
        self.assertTrue(any(c["markers"] == ['data-test="no-results"'] for c in values["checks"]))

    def test_parser_challenge_and_error_survive_page_change_and_snapshot(self):
        class Transport:
            @telemetry.http_request
            def get(self, url):
                return (
                    b'<title>Access denied</title><div id="cf-challenge-running">PRIVATE</div>',
                    200,
                    url,
                )

        publisher = Publisher()
        with self.database() as store, telemetry.observe("upwork", "fixture", publisher) as state:
            collect(store, upwork, Transport(), source_url=URL, max_requests=1, pause=0)
            error = state.values["last_errors"][-1]
            self.assertEqual("upwork_browser_challenge", error["reason"])
            self.assertTrue(any("#cf-challenge-running" in c["markers"] for c in error["checks"]))
            task = dict(
                url=upwork.start_url("video") + "&per_page=20", id=8, kind="listing", attempts=2
            )
            telemetry.task_started("upwork", task)
            telemetry.progress({"tasks": {"pending": 0}})
            telemetry.stage("разбор страницы")
            self.assertEqual("video", state.values["page_context"]["keywords"])
            self.assertIsNone(state.values["page_context"]["category"])
            self.assertIsNone(state.values["http_status"])
            self.assertEqual([], state.values["checks"])
            self.assertEqual(error, state.values["last_errors"][-1])
            self.assertEqual(2, state.values["attempt"])
            for i in range(10):
                telemetry.task_error(RuntimeError("PRIVATE"))
            self.assertEqual(5, len(state.values["last_errors"]))
            self.assertNotIn("PRIVATE", json.dumps(publisher.calls))

    def test_monitor_wait_exposes_cycle_and_due_time_after_transport_close(self):
        from fl_curiosity.__main__ import main

        publisher = Publisher()
        closed = []

        class Transport:
            solves = 0

            def __init__(self, *a, **kw):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                closed.append(True)

            @telemetry.http_request
            def get(self, url):
                return BODY.read_bytes(), 200, url

        snapshots = []
        clock = [0.0]

        def sleep(seconds):
            self.assertTrue(closed)
            snapshots.append(dict(telemetry.CURRENT.get().values))
            clock[0] += seconds

        with (
            self.database() as store,
            telemetry.observe("upwork", "fixture", publisher) as state,
            patch("fl_curiosity.__main__.HubTransport", Transport),
            patch("fl_curiosity.__main__.time.monotonic", side_effect=lambda: clock[0]),
            patch("fl_curiosity.__main__.time.sleep", side_effect=sleep),
            redirect_stdout(io.StringIO()),
        ):
            database = store.db.execute("PRAGMA database_list").fetchone()[2]
            self.assertEqual(
                0,
                main(
                    [
                        "--db",
                        database,
                        "monitor",
                        "upwork",
                        "--url",
                        URL,
                        "--latest-only",
                        "--cycles",
                        "2",
                        "--interval",
                        "30",
                        "--max-requests",
                        "1",
                        "--pause",
                        "0",
                    ]
                ),
            )
            self.assertEqual(2, state.values["cycle"])
        self.assertEqual(30, len(snapshots))
        self.assertEqual(1, snapshots[0]["cycle"])
        self.assertEqual(30, snapshots[0]["wait"]["seconds"])
        self.assertEqual("интервал после закрытия транспорта", snapshots[0]["wait"]["reason"])
        self.assertEqual(2, len(closed))
        # The direct waiting contract is also usable by non-CLI workers.
        with telemetry.observe("upwork", "fixture", publisher) as state:
            telemetry.stage("цикл", cycle=2)
            with telemetry.waiting("интервал после закрытия транспорта", 60):
                self.assertEqual(60, state.values["wait"]["seconds"])
                self.assertIsNotNone(state.values["wait"]["next_at"])
                self.assertEqual(2, state.values["cycle"])
            self.assertIsNone(state.values["wait"])

    @unittest.skipUnless(
        telemetry.SDK.is_file() and (telemetry.SDK.parent.parent / "event_bus/server.py").is_file(),
        "requires the separate web-monitors project",
    )
    def test_real_sdk_and_isolated_intake_keep_context_history_and_waiting(self):
        from http.server import ThreadingHTTPServer

        def load(name, path):
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module

        track = load("upwork_test_track", telemetry.SDK)
        intake = load("upwork_test_intake", telemetry.SDK.parent.parent / "event_bus/server.py")
        root = TMP_DIR / "telemetry-tests"
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as directory:
            path = Path(directory) / "events.sqlite"
            # This separately loaded intake owns only the disposable parser test root.
            intake.ROOT = Path(directory)
            database = intake.Store(path)
            server = ThreadingHTTPServer(("127.0.0.1", 0), intake.Handler)
            server.store = database
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            publisher = track.Reporter(
                "upwork", endpoint=f"http://127.0.0.1:{server.server_port}/api/events", heartbeat=60
            )
            try:
                with telemetry.observe("upwork", "isolated", publisher) as state:
                    task = dict(url=URL, id=1, kind="listing", attempts=1)
                    telemetry.task_started("upwork", task)
                    telemetry.task_error(HTTPFailure("PRIVATE", status_code=403), status=403)

                    class Transport:
                        @telemetry.http_request
                        def get(self, url):
                            return BODY.read_bytes(), 200, url

                    with self.database() as store:
                        collect(store, upwork, Transport(), source_url=URL, max_requests=1, pause=0)
                    telemetry.stage("разбор страницы")
                    telemetry.progress({"tasks": {"pending": 0}})
                    with telemetry.waiting("интервал после закрытия транспорта", 60):
                        self.assertTrue(publisher.flush())
                        worker = next(
                            w
                            for w in database.snapshot("upwork")["workers"]
                            if w["worker"] == "collector"
                        )
                        self.assertEqual("waiting", worker["status"])
                        self.assertEqual(URL, worker["values"]["page_context"]["public_url"])
                        self.assertEqual(60, worker["values"]["wait"]["seconds"])
                        before = worker["step_at"]
                        publisher._emit("heartbeat", "__process__")
                        self.assertTrue(publisher.flush())
                        worker = next(
                            w
                            for w in database.snapshot("upwork")["workers"]
                            if w["worker"] == "collector"
                        )
                        self.assertEqual(before, worker["step_at"])
                    self.assertTrue(publisher.flush())
                    self.assertEqual(0, publisher.dropped)
            finally:
                publisher.close()
                server.shutdown()
                thread.join(2)
                server.server_close()
                database.close()
            database = intake.Store(path)
            try:
                worker = next(
                    w for w in database.snapshot("upwork")["workers"] if w["worker"] == "collector"
                )
                self.assertIsNone(worker["values"]["wait"])
                self.assertEqual("http_403", worker["values"]["last_errors"][-1]["reason"])
                self.assertEqual(2, worker["values"]["last_save"]["records"])
                self.assertEqual(URL, worker["values"]["page_context"]["public_url"])
                history = database.history("upwork", limit=1000)
                self.assertTrue(any(e["type"].endswith(".waiting") for e in history))
                self.assertNotIn("PRIVATE", json.dumps(history))
                self.assertTrue(all(len(json.dumps(e).encode()) < 65536 for e in history))
            finally:
                database.close()

    def test_broken_publisher_preserves_commit_and_original_wait_exception(self):
        class Broken:
            def __getattr__(self, name):
                raise OSError("PRIVATE")

        class Transport:
            @telemetry.http_request
            def get(self, url):
                return BODY.read_bytes(), 200, url

        with self.database() as store, telemetry.observe("upwork", "isolated", Broken()) as state:
            result = collect(store, upwork, Transport(), source_url=URL, max_requests=1, pause=0)
            self.assertEqual(2, result["observed_records"])
            error = RuntimeError("original")
            with self.assertRaises(RuntimeError) as caught:
                with telemetry.waiting("между заданиями", 1):
                    raise error
            self.assertIs(error, caught.exception)
            self.assertIsNone(state.values["wait"])


if __name__ == "__main__":
    unittest.main()
