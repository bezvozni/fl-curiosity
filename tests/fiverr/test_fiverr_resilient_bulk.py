"""Offline regressions: real unavailable response plus bounded failure scenarios."""

from contextlib import closing
from pathlib import Path
import sqlite3
from unittest.mock import Mock, patch
import unittest
from fl_curiosity.fiverr.contracts import read_json, write_json
from fl_curiosity.fiverr.parsing.availability import unavailable_evidence, NOTICE
from fl_curiosity.fiverr.internals.collection_health import Health
from fl_curiosity.tests.fiverr.test_fiverr_bulk_details import BulkTests
from fl_curiosity.tests.fiverr.test_fiverr_modules import URL
from fl_curiosity.tests.paths import FIVERR_FIXTURES

BASE = FIVERR_FIXTURES


class ResilientBulkTests(BulkTests):
    def unavailable_body(self):
        return (BASE / "unavailable-000245.html").read_text(encoding="utf-8")

    def test_real_unavailable_homepage_redirect_and_negative_controls(self):
        body = (BASE / "unavailable-000441.html").read_text(encoding="utf-8")
        evidence = unavailable_evidence(body)
        self.assertIsNotNone(evidence)
        self.assertEqual(evidence["canonical"], "https://www.fiverr.com/")
        self.assertIsNone(unavailable_evidence(body.replace(NOTICE, "Welcome to Fiverr")))
        self.assertIsNone(
            unavailable_evidence(body.replace("https://www.fiverr.com/", "https://example.com/"))
        )
        cfg, items = self.config(n=1, budget=1)
        result = self.run_bulk(
            cfg, items, requester=Mock(return_value=Mock(status_code=200, text=body, headers={}))
        )
        self.assertEqual(result["unavailable_gigs"], 1)
        self.assertEqual(result["failed_gigs"], 0)
        with closing(sqlite3.connect(cfg["database"])) as db:
            self.assertEqual(db.execute("select count(*) from gigs").fetchone()[0], 0)

    def test_real_unavailable_response_then_valid_gig_and_provenance(self):
        body = self.unavailable_body()
        evidence = unavailable_evidence(body)
        self.assertEqual(evidence["evidence"], "explicit_fiverr_notice")
        self.assertIsNone(unavailable_evidence(body.replace(NOTICE, "A category page")))
        self.assertIsNone(unavailable_evidence(self.body))
        cfg, items = self.config(n=2, budget=2)
        cfg["workers"] = 1
        request = Mock(
            side_effect=[
                Mock(status_code=200, text=body, headers={}),
                self.requester(items[1]["url"], cfg, "TEST"),
            ]
        )
        result = self.run_bulk(cfg, items, requester=request)
        self.assertTrue(result["complete"], result)
        self.assertEqual(
            (result["saved_gigs"], result["unavailable_gigs"], result["failed_gigs"]), (1, 1, 0)
        )
        state = read_json(self.root / "run/state/000000.json")
        event = read_json(state["diagnostic_file"])
        self.assertTrue(Path(event["html_file"]).exists())
        self.assertEqual(event["item"], items[0])
        with closing(sqlite3.connect(cfg["database"])) as db:
            self.assertEqual(db.execute("select count(*) from gigs").fetchone()[0], 1)
            self.assertEqual(
                db.execute(
                    "select program_key from observation_provenance where observation_id=?",
                    (state["diagnostic_observation_id"],),
                ).fetchone()[0],
                "fiverr_bulk_details",
            )
            self.assertEqual(db.execute("pragma foreign_key_check").fetchall(), [])
        replay = self.run_bulk(
            cfg,
            items,
            requester=Mock(side_effect=AssertionError("cached error must not cost money")),
        )
        self.assertEqual(replay["requests_reserved"], 2)
        self.assertTrue(replay["complete"])

    def test_isolated_error_is_preserved_but_later_valid_gig_is_saved(self):
        cfg, items = self.config(n=2, budget=2)
        cfg["workers"] = 1
        request = Mock(
            side_effect=[
                Mock(status_code=200, text="<html>unexpected full content</html>", headers={}),
                self.requester(items[1]["url"], cfg, "TEST"),
            ]
        )
        result = self.run_bulk(cfg, items, requester=request)
        self.assertTrue(result["finished"])
        self.assertFalse(result["complete"])
        self.assertEqual((result["failed_gigs"], result["saved_gigs"]), (1, 1))
        self.assertIsNone(result["error"])
        state = read_json(self.root / "run/state/000000.json")
        event = read_json(state["diagnostic_file"])
        self.assertEqual(
            Path(event["html_file"]).read_text(encoding="utf-8"),
            "<html>unexpected full content</html>",
        )
        self.assertEqual(event["stage"], "validate_response")
        self.assertTrue(event["loader_exception"]["frames"])

    def test_repeated_blocking_stops_with_bounded_inflight_requests(self):
        cfg, items = self.config(n=40, budget=40)
        request = Mock(return_value=Mock(status_code=403, text="<html>blocked</html>", headers={}))
        result = self.run_bulk(cfg, items, requester=request)
        self.assertEqual(result["error"], "circuit_breaker_transport_consecutive_errors")
        self.assertLessEqual(request.call_count, 5 + cfg["workers"] - 1)
        self.assertGreater(result["pending_gigs"], 0)
        self.assertEqual(
            len(list((self.root / "run/diagnostics").rglob("*.json"))), request.call_count
        )

    def test_provider_auth_payment_and_rate_limit_stop_immediately(self):
        for status in (401, 402, 407, 429):
            with self.subTest(status=status):
                # Each sub-case gets a fresh acquisition directory/database.
                with self.subTest():
                    self.setUp()
                    cfg, items = self.config(n=10, budget=10)
                    cfg["workers"] = 1
                    request = Mock(
                        return_value=Mock(
                            status_code=status,
                            text="provider error",
                            headers={"Retry-After": "120"},
                        )
                    )
                    result = self.run_bulk(cfg, items, requester=request)
                    self.assertEqual(request.call_count, 1)
                    self.assertEqual(result["error"], "http_" + str(status))

    def test_write_failure_stops_without_deadlock_and_keeps_raw(self):
        cfg, items = self.config(n=8, budget=8)
        cfg["workers"] = 1
        with patch(
            "fl_curiosity.fiverr.internals.bulk_details.save_gig",
            side_effect=sqlite3.OperationalError("disk failure"),
        ):
            result = self.run_bulk(cfg, items, requester=self.requester)
        self.assertEqual(self.calls, 1)
        self.assertEqual(result["error"], "OperationalError")
        state = read_json(self.root / "run/state/000000.json")
        self.assertEqual(state["failure_stage"], "write")
        self.assertTrue(Path(state["raw_file"]).exists())
        self.assertTrue(Path(state["parsed_file"]).exists())

    def test_parse_failure_continues_and_keeps_strict_parser(self):
        cfg, items = self.config(n=2, budget=2)
        cfg["workers"] = 1
        from fl_curiosity.fiverr.internals.gig import parse_gig

        calls = 0

        def parser(*args):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise ValueError("missing_required_field")
            return parse_gig(*args)

        with patch("fl_curiosity.fiverr.internals.bulk_details.parse_gig", side_effect=parser):
            result = self.run_bulk(cfg, items, requester=self.requester)
        self.assertEqual((result["failed_gigs"], result["saved_gigs"]), (1, 1))
        self.assertIsNone(result["error"])

    def test_alternating_errors_trigger_ratio_breaker(self):
        health = Health()
        reason = None
        for n in range(20):
            reason = health.observe("transport", n % 2 == 0)
        self.assertEqual(reason, "circuit_breaker_transport_error_ratio")

    def test_ratio_stop_is_honored_even_when_last_response_succeeds(self):
        cfg, items = self.config(n=25, budget=25)
        cfg["workers"] = 1

        def request(url, config, credential):
            index = int(url[len(URL) :])
            if index % 2 == 0:
                return Mock(status_code=403, text="blocked", headers={})
            return self.requester(url, config, credential)

        wrapped = Mock(side_effect=request)
        result = self.run_bulk(cfg, items, requester=wrapped)
        self.assertEqual(result["error"], "circuit_breaker_transport_error_ratio")
        self.assertEqual(wrapped.call_count, 20)
        self.assertEqual(
            (result["saved_gigs"], result["failed_gigs"], result["pending_gigs"]), (10, 10, 5)
        )

    def test_execution_throttles_globally_without_changing_frozen_config(self):
        import time

        cfg, items = self.config(n=3, budget=3)
        original = dict(cfg)
        starts = []
        write_json(
            self.root / "run/execution.json", {"workers": 2, "min_request_interval_seconds": 0.15}
        )

        def request(*args):
            starts.append(time.monotonic())
            return self.requester(*args)

        result = self.run_bulk(cfg, items, requester=request)
        self.assertTrue(result["complete"])
        self.assertEqual(cfg, original)
        self.assertEqual(result["workers"], 2)
        self.assertLessEqual(self.peak, 2)
        self.assertTrue(all(b - a >= 0.12 for a, b in zip(starts, starts[1:])), starts)

    def test_invalid_execution_stops_before_any_request(self):
        cfg, items = self.config()
        write_json(self.root / "run/execution.json", {"workers": cfg["workers"] + 1})
        request = Mock()
        with self.assertRaisesRegex(ValueError, "invalid_execution_workers"):
            self.run_bulk(cfg, items, requester=request)
        request.assert_not_called()

    def test_request_pacing_survives_delayed_loader_preparation(self):
        import threading
        import time
        from fl_curiosity.fiverr.internals.gig_loader import load_gig

        cfg, items = self.config(n=3, budget=3)
        released = threading.Event()
        starts = []
        write_json(
            self.root / "run/execution.json",
            {"workers": 3, "min_request_interval_seconds": 0.15},
        )

        def loader(source, target, **options):
            if read_json(source)["acquisition_id"].endswith(":0"):
                self.assertTrue(released.wait(3))
            return load_gig(source, target, **options)

        def request(*args):
            starts.append(time.monotonic())
            released.set()
            return self.requester(*args)

        result = self.run_bulk(cfg, items, loader=loader, requester=request)
        self.assertTrue(result["complete"], result)
        self.assertTrue(all(b - a >= 0.12 for a, b in zip(starts, starts[1:])), starts)

    def test_rate_limited_worker_cancels_waiting_request_before_payment(self):
        cfg, items = self.config(n=4, budget=4)
        write_json(
            self.root / "run/execution.json", {"workers": 3, "min_request_interval_seconds": 1}
        )
        request = Mock(return_value=Mock(status_code=429, text="limited", headers={}))
        result = self.run_bulk(cfg, items, requester=request)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(result["requests_reserved"], 1)
        self.assertEqual(result["error"], "http_429")


if __name__ == "__main__":
    unittest.main()
