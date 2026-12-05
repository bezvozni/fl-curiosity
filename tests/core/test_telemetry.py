"""Monitoring is opt-in, failure-isolated and counts only committed observations."""

import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fl_curiosity import freelancehunt, telemetry
from fl_curiosity.model import Page, ParseError, Record
from fl_curiosity.runner import collect
from fl_curiosity.store import Store
from fl_curiosity.transport import HTTPFailure
from fl_curiosity.tests.paths import CORE_FIXTURES, TMP_DIR


class Publisher:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def record(*args, **kwargs):
            self.calls.append((name, args, dict(kwargs)))

        return record


class TelemetryTests(unittest.TestCase):
    @contextmanager
    def database(self):
        root = TMP_DIR / "telemetry-tests"
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as directory:
            store = Store(Path(directory) / "test.sqlite")
            try:
                yield store
            finally:
                store.close()

    def test_library_call_stays_silent(self):
        @telemetry.worker("test")
        def value():
            return 42

        with patch.object(telemetry, "reporter", side_effect=AssertionError("must not load SDK")):
            self.assertEqual(42, value())
            telemetry.progress({"tasks": {"done": 0}})

    def test_real_response_commits_and_reports_observations(self):
        body = (CORE_FIXTURES / "fh-listing.json").read_bytes()

        class Transport:
            @telemetry.http_request
            def get(self, url):
                return body, 200, url

        publisher = Publisher()
        with (
            self.database() as store,
            telemetry.observe("freelancehunt", "fixture", publisher) as state,
        ):
            result = collect(
                store, freelancehunt, Transport(), max_requests=1, details=False, pause=0
            )
            self.assertEqual(50, result["observed_records"])
            self.assertEqual(50, state.values["saved_records"])
            self.assertEqual(1, state.values["saves"])
            self.assertEqual(1, state.values["requests"])
            self.assertEqual(len(body), state.values["bytes"])
            self.assertIn("queue_pending", state.values)
        self.assertEqual("close", publisher.calls[-1][0])
        self.assertTrue(
            any(method == "event" and args == ("saved",) for method, args, _ in publisher.calls)
        )

    def test_rollback_does_not_report_save(self):
        publisher = Publisher()
        with (
            self.database() as store,
            telemetry.observe("freelancehunt", "rollback", publisher) as state,
        ):
            run = store.start("freelancehunt", freelancehunt.start_url())
            task = store.claim(run, "test")
            with self.assertRaises(ParseError):
                store.finish(
                    task, Page([Record("1", "project", "", freelancehunt.start_url())], []), b"bad"
                )
            self.assertEqual(0, state.values["saves"])
            self.assertIsNone(state.values["saved_records"])

    def test_request_error_is_sanitized_and_original_error_survives(self):
        publisher = Publisher()
        error = HTTPFailure(
            "https://user:password@proxy/?token=private", status_code=403, blocked=True
        )

        @telemetry.http_request
        def fail():
            raise error

        with telemetry.observe("fiverr", "test", publisher) as state:
            with self.assertRaises(HTTPFailure) as caught:
                fail()
            self.assertIs(error, caught.exception)
            self.assertEqual(1, state.values["request_errors"])
        payload = json.dumps(publisher.calls)
        self.assertNotIn("password", payload)
        self.assertNotIn("private", payload)
        self.assertIn("403", payload)

    def test_task_failure_is_distinct_from_http_error(self):
        with self.database() as store, telemetry.observe("upwork", "failure", Publisher()) as state:
            run = store.start("upwork", "https://www.upwork.com/nx/search/jobs/")
            task = store.claim(run, "test")
            store.fail(task, "blocked", blocked=True)
            self.assertEqual(1, state.values["task_errors"])
            self.assertEqual(0, state.values["request_errors"])

    def test_parallel_http_calls_share_safe_counters(self):
        @telemetry.http_request
        def get():
            return b"data", 200, "https://www.fiverr.com/"

        async def run():
            await asyncio.gather(*(asyncio.to_thread(get) for _ in range(20)))

        with telemetry.observe("fiverr", "parallel", Publisher()) as state:
            asyncio.run(run())
            self.assertEqual(20, state.values["requests"])
            self.assertEqual(80, state.values["bytes"])

    def test_missing_sdk_does_not_block_parser(self):
        with patch.object(telemetry, "reporter", side_effect=FileNotFoundError):
            with telemetry.observe("upwork", "test") as state:
                self.assertIsNone(state)
                self.assertIsNone(telemetry.CURRENT.get())

    def test_broken_publisher_does_not_change_result(self):
        class Broken:
            def __getattr__(self, name):
                raise OSError("unavailable")

        @telemetry.http_request
        def get():
            return b"ok", 200, "url"

        with telemetry.observe("fiverr", "test", Broken()):
            self.assertEqual(b"ok", get()[0])

    def test_snapshot_preserves_zero_false_and_excludes_private_fields(self):
        with telemetry.observe("fiverr", "test", Publisher()) as state:
            telemetry.progress(
                {
                    "saved_gigs": 0,
                    "complete": False,
                    "items_total": 10,
                    "query": "private",
                    "database": "private",
                    "error": "private",
                }
            )
            self.assertEqual(0, state.values["saved_gigs"])
            self.assertIs(False, state.values["complete"])
            self.assertNotIn("query", state.values)
            self.assertNotIn("database", state.values)
            self.assertNotIn("error", state.values)

    def test_cli_preserves_arguments_and_nonzero_exit(self):
        from fl_curiosity.monitored import main

        publisher = Publisher()

        def command(module, **kwargs):
            import sys

            self.assertEqual(["fl_curiosity", "collect", "fiverr", "--max-requests", "1"], sys.argv)
            raise SystemExit(2)

        with (
            patch.object(telemetry, "reporter", return_value=publisher),
            patch("runpy.run_module", side_effect=command),
        ):
            with self.assertRaises(SystemExit) as caught:
                main(["fl_curiosity", "collect", "fiverr", "--max-requests", "1"])
        self.assertEqual(2, caught.exception.code)
        self.assertTrue(any(method == "failed" for method, _, _ in publisher.calls))
        self.assertIsNone(telemetry.CURRENT.get())


if __name__ == "__main__":
    unittest.main()
