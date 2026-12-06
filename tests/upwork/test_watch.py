"""Global discovery/detail priorities, durable IP pacing and task failure isolation."""

import json
import html
from copy import deepcopy
from pathlib import Path
import tempfile
import threading
import time
import subprocess
import sys
import unittest

from fl_curiosity.tests.paths import REPO_ROOT, STATE_TESTS
from fl_curiosity.model import Page, Record, Request
from fl_curiosity.runner import Acquisition, save_task
from fl_curiosity.store import Store
from fl_curiosity.transport import HTTPFailure
from fl_curiosity.upwork.polite import RateGate
from fl_curiosity.upwork.watch import SOURCE, Watch, partition_sources, run_watch


class WatchTests(unittest.TestCase):
    def test_auto_admission_skips_cooldown_and_inflight_ip_aliases_until_close(self):
        from unittest.mock import patch
        from fl_curiosity.tests.core.test_managed_transport import HTTP, Hub
        from fl_curiosity.upwork.polite import PoliteTransport

        class SnapshotHub(Hub):
            def __init__(self):
                super().__init__()
                self.reads = 0

            def status(self):
                self.reads += 1
                return {
                    "providers": [
                        dict(id=name, exit_ip=ip, healthy=True, available=True, auto_select=auto)
                        for name, ip, auto in (
                            ("cooled", "192.0.2.1", True),
                            ("manual", "192.0.2.4", False),
                            ("warm", "192.0.2.2", True),
                            ("alias", "192.0.2.2", True),
                            ("other", "192.0.2.3", True),
                        )
                    ]
                }

        hub = SnapshotHub()
        gate = RateGate(threading.Event())
        gate.state["ips"]["192.0.2.1"] = {"due": time.time() + 900, "failures": 4}
        history = deepcopy(gate.state)
        transports = [PoliteTransport(("www.upwork.com",), gate=gate, hub=hub) for _ in range(3)]
        with patch(
            "fl_curiosity.transport.requests.Session", side_effect=lambda **kw: HTTP(hub.route)
        ):
            try:
                transports[0]._open()
                transports[1]._open()
                self.assertEqual(["warm", "other"], [x["provider"] for x in hub.acquired])
                # A stale public snapshot must not reassign an owned IP, even
                # through another provider ID. An open lease never reselects.
                transports[0]._open()
                self.assertEqual(2, hub.reads)
                self.assertEqual(2, len(hub.acquired))
                transports[0].close()
                transports[2]._open()
                self.assertEqual("warm", hub.acquired[-1]["provider"])
                self.assertTrue(all(t.provider == "auto" for t in transports))
                self.assertEqual(history, gate.state)
            finally:
                for transport in transports:
                    transport.close()

    def test_auto_admission_prefers_clear_then_passed_routes_and_skips_unpayable(self):
        def provider(name, ip, outcome=None, **report):
            row = dict(id=name, exit_ip=ip, healthy=True, available=True, auto_select=True)
            if outcome is not None or report:
                report.setdefault("exit_ip", ip)
                report["passability"] = {"last_outcome": outcome}
                row["page_checks"] = {"upwork": report}
            return row

        providers = [
            provider("failed", "192.0.2.1", "failed", result="captcha", captcha=True),
            provider("blocked", "192.0.2.2", "blocked", result="blocked"),
            provider("unchecked", "192.0.2.3"),
            provider("stale", "192.0.2.4", "clear", result="page", captcha=False, exit_ip="x"),
            provider("error", "192.0.2.5", "error", result="mixed", captcha=True),
            provider("passed", "192.0.2.6", "passed", result="page", captcha=True),
            provider("clear", "192.0.2.7", "clear", result="mixed", captcha=False),
        ]
        gate = RateGate(threading.Event())
        picked = []
        while (selected := gate.pin_provider(providers)) is not None:
            picked.append(selected[0])
        # A report for another exit counts as unchecked, kept in Hub order.
        self.assertEqual(["clear", "passed", "unchecked", "stale", "error"], picked)

    def test_release_timeout_holds_ip_until_lease_ttl_instead_of_failing_close(self):
        from unittest.mock import patch
        from fl_curiosity.tests.core.test_managed_transport import ADDRESS, HTTP, Hub
        from fl_curiosity.upwork.polite import PoliteTransport

        hub = Hub()
        hub.status = lambda: {
            "providers": [
                dict(id="warm", exit_ip=ADDRESS, healthy=True, available=True, auto_select=True)
            ]
        }
        gate = RateGate(threading.Event())
        transport = PoliteTransport(("www.upwork.com",), gate=gate, hub=hub)
        with patch("fl_curiosity.transport.requests.Session", return_value=HTTP(hub.route)):
            transport._open()
        with (
            patch.object(hub, "release", side_effect=TimeoutError()),
            patch("fl_curiosity.transport.time.sleep"),
        ):
            transport.close()
        self.assertIsNone(transport.route)
        self.assertEqual(set(), gate.route_ips)
        entry = gate.state["ips"][ADDRESS]
        self.assertEqual(0, entry["failures"])
        self.assertGreater(entry["due"], time.time() + 800)
        self.assertIsNone(gate.pin_provider(hub.status()["providers"]))

    def test_auto_admission_snapshot_failure_keeps_existing_hub_path_and_explicit_provider(self):
        from unittest.mock import patch
        from fl_curiosity.tests.core.test_managed_transport import HTTP, Hub
        from fl_curiosity.upwork.polite import PoliteTransport

        for requested, snapshot in (
            ("auto", TimeoutError()),
            ("auto", {"providers": []}),
            ("auto", {"providers": ["invalid"]}),
            ("fixture-provider", AssertionError("Explicit selection must not inspect status")),
        ):
            with self.subTest(requested=requested, snapshot=type(snapshot).__name__):
                hub = Hub()

                def status():
                    if isinstance(snapshot, Exception):
                        raise snapshot
                    return snapshot

                hub.status = status
                gate = RateGate(threading.Event())
                with (
                    patch("fl_curiosity.transport.requests.Session", return_value=HTTP(hub.route)),
                    PoliteTransport(
                        ("www.upwork.com",), gate=gate, hub=hub, provider=requested
                    ) as transport,
                ):
                    transport._open()
                    self.assertEqual(requested, hub.acquired[0]["provider"])

    def test_auto_admission_cleans_failed_open_but_keeps_unreleased_route_pin(self):
        from unittest.mock import patch
        from fl_curiosity.tests.core.test_managed_transport import HTTP, Hub
        from fl_curiosity.upwork.polite import PoliteTransport

        hub = Hub()
        hub.status = lambda: {
            "providers": [
                dict(id="warm", exit_ip="192.0.2.2", healthy=True, available=True, auto_select=True)
            ]
        }
        gate = RateGate(threading.Event())
        first = PoliteTransport(("www.upwork.com",), gate=gate, hub=hub)
        with patch(
            "fl_curiosity.transport.requests.Session", side_effect=RuntimeError("fixture_open")
        ):
            with self.assertRaisesRegex(RuntimeError, "fixture_open"):
                first._open()
        self.assertEqual(["managed-test"], hub.released)
        second = PoliteTransport(("www.upwork.com",), gate=gate, hub=hub)
        with patch("fl_curiosity.transport.requests.Session", return_value=HTTP(hub.route)):
            second._open()
            self.assertEqual("warm", hub.acquired[-1]["provider"])
            with patch.object(hub, "release", side_effect=RuntimeError("fixture_release")):
                with self.assertRaisesRegex(RuntimeError, "fixture_release"):
                    second.close()
            # The exact lease is still owned; a failed release cannot unpin it.
            third = PoliteTransport(("www.upwork.com",), gate=gate, hub=hub)
            try:
                third._open()
                self.assertEqual("auto", hub.acquired[-1]["provider"])
            finally:
                third.close()
                second.close()

    def test_auto_admission_rechecks_actual_lease_ip_before_target_http(self):
        from unittest.mock import patch
        from fl_curiosity.tests.core.test_managed_transport import HTTP, Hub
        from fl_curiosity.upwork.polite import PoliteTransport

        hub = Hub()
        hub.status = lambda: {
            "providers": [
                dict(id="warm", exit_ip="192.0.2.2", healthy=True, available=True, auto_select=True)
            ]
        }
        hub.route["session_report"]["exit_ip"] = "192.0.2.1"
        gate = RateGate(threading.Event())
        gate.state["ips"]["192.0.2.1"] = {"due": time.time() + 900, "failures": 4}
        before = deepcopy(gate.state)
        http = HTTP(hub.route)
        with (
            patch("fl_curiosity.transport.requests.Session", return_value=http),
            PoliteTransport(("www.upwork.com",), gate=gate, hub=hub) as transport,
        ):
            with self.assertRaisesRegex(HTTPFailure, "^Upwork route cooling down$"):
                transport.get(SOURCE)
            self.assertEqual("warm", hub.acquired[0]["provider"])
            self.assertEqual([], http.calls)
            self.assertEqual(before, gate.state)
        self.assertEqual(["managed-test"], hub.released)

    def test_gateway_closed_session_keeps_retry_contract_through_polite_transport(self):
        from unittest.mock import Mock, patch
        from fl_curiosity.tests.core.test_managed_transport import ADDRESS, HTTP
        from fl_curiosity.transport import HubLeaseUnavailable
        from fl_curiosity.upwork.polite import PoliteTransport

        gateway = Mock()
        gateway.create_session.return_value = {
            "session_id": "managed-test",
            "site": "upwork",
            "route": "fixture-provider",
            "exit_ip": ADDRESS,
            "expires_at": time.time() + 900,
            "proxy_url": "http://managed-test:pw@127.0.0.1:1234",
            "cookies": [],
            "user_agent": "Test",
        }
        gateway.check_session.return_value = {
            "action": "closed",
            "reason": "blocked",
            "error": "no_healthy_provider",
            "retryable": True,
        }
        http = HTTP({"local_proxy_url": "http://managed-test:pw@127.0.0.1:1234"})
        gate = RateGate(threading.Event(), per_ip=0, global_pause=0)
        with (
            patch("fl_curiosity.transport.requests.Session", return_value=http),
            PoliteTransport(
                ("www.upwork.com",),
                gate=gate,
                gateway=gateway,
                use_session=True,
                solve_challenges=True,
            ) as transport,
        ):
            with self.assertRaises(HubLeaseUnavailable) as caught:
                transport.get(SOURCE)
            self.assertEqual(1, http.calls.count(SOURCE))
        watch = Watch(self.store)
        role, task = watch.choose(0)
        acquired = Acquisition()
        acquired.error = caught.exception
        watch.accept(role, task, acquired)
        self.assertFalse(watch.fatal)
        saved = dict(
            self.store.db.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
        )
        self.assertEqual("pending", saved["status"])
        self.assertEqual(0, saved["attempts"])

    def pinned_detail_failure(self, watch, identity="~01", reason="Solver failed: SolverUnsettled"):
        self.head(watch, [identity], next_page=False)
        _, task = watch.choose(1)
        self.store.fail(
            task,
            reason,
            body=b"retained unknown response",
            status_code=403,
            blocked=True,
            permanent=True,
        )
        return dict(
            self.store.db.execute(
                "SELECT t.id,t.run_id,t.status,t.error,t.attempts,t.kind,r.platform,r.scope "
                "FROM tasks t JOIN runs r ON r.id=t.run_id WHERE t.id=?",
                (task["id"],),
            ).fetchone()
        )

    def test_pinned_unknown_detail_stays_unchanged_while_new_jobs_are_saved(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        pin = self.pinned_detail_failure(watch)
        watch.state["quarantined_detail_tasks"] = [pin]
        before_task = dict(
            self.store.db.execute("SELECT * FROM tasks WHERE id=?", (pin["id"],)).fetchone()
        )
        before_response = tuple(
            self.store.db.execute(
                "SELECT * FROM responses WHERE task_id=?", (pin["id"],)
            ).fetchone()
        )
        resumed = Watch(
            self.store, json.loads(json.dumps(watch.state)), minimum_poll=0, maximum_poll=0
        )
        self.assertFalse(resumed.fatal)
        self.head(resumed, ["~02", "~01"], next_page=False)
        self.assertFalse(resumed.fatal)
        role, task = resumed.choose(1)
        self.assertEqual("detail", role)
        self.assertNotEqual(pin["id"], task["id"])
        successful = Acquisition()
        successful.body, successful.status = b"new detail", 200
        successful.page = Page([Record("~02", "job", "New job", task["url"], "Details")], [])
        resumed.accept(role, task, successful)
        self.assertFalse(resumed.fatal)
        self.assertIsNone(resumed.choose(1))
        self.assertIsNone(resumed.candidate(pin["run_id"], "never-retry", "detail"))
        restarted = Watch(self.store, json.loads(json.dumps(resumed.state)))
        self.assertFalse(restarted.fatal)
        self.assertEqual([pin], restarted.state["quarantined_detail_tasks"])
        self.assertEqual(1, restarted.result(force=True)["blocked_jobs"])
        self.assertEqual(
            before_task,
            dict(self.store.db.execute("SELECT * FROM tasks WHERE id=?", (pin["id"],)).fetchone()),
        )
        self.assertEqual(
            before_response,
            tuple(
                self.store.db.execute(
                    "SELECT * FROM responses WHERE task_id=?", (pin["id"],)
                ).fetchone()
            ),
        )

    def test_quarantined_task_is_never_dispatched_even_for_an_otherwise_retryable_error(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        pin = self.pinned_detail_failure(watch, reason="Browser challenge")
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET ready_at=0 WHERE id=?", (pin["id"],))
        watch.state["quarantined_detail_tasks"] = [pin]
        resumed = Watch(self.store, watch.state)
        self.assertFalse(resumed.fatal)
        self.assertIsNone(resumed.candidate(pin["run_id"], "never-retry", "detail"))
        row = dict(self.store.db.execute("SELECT * FROM tasks WHERE id=?", (pin["id"],)).fetchone())
        self.assertEqual("blocked", row["status"])
        self.assertEqual(pin["attempts"], row["attempts"])

    def test_quarantine_pin_rejects_changed_saved_attempt_error_or_status(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        pin = self.pinned_detail_failure(watch)
        watch.state["quarantined_detail_tasks"] = [pin]
        for field, changed in (
            ("attempts", pin["attempts"] + 1),
            ("error", "Browser challenge"),
            ("status", "pending"),
        ):
            with self.subTest(field=field):
                with self.store.db:
                    self.store.db.execute(
                        f"UPDATE tasks SET {field}=? WHERE id=?", (changed, pin["id"])
                    )
                state = json.loads(json.dumps(watch.state))
                resumed = Watch(self.store, state)
                self.assertTrue(resumed.fatal)
                calls = []
                self.assertTrue(
                    run_watch(
                        self.store,
                        lambda: calls.append(True),
                        state=state,
                        workers=2,
                        max_requests=1,
                    )["fatal"]
                )
                self.assertEqual([], calls)
                with self.store.db:
                    self.store.db.execute(
                        f"UPDATE tasks SET {field}=? WHERE id=?", (pin[field], pin["id"])
                    )

    def test_quarantine_pin_schema_and_row_identity_must_match_exactly(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        pin = self.pinned_detail_failure(watch)
        malformed = [
            None,
            {},
            [None],
            [{key: value for key, value in pin.items() if key != "kind"}],
        ]
        for field, value in (
            ("id", True),
            ("attempts", True),
            ("run_id", "another-run"),
            ("kind", "listing"),
            ("platform", "fiverr"),
            ("scope", "full"),
        ):
            malformed.append([{**pin, field: value}])
        malformed.append([{**pin, "extra": "not a pin field"}])
        for items in malformed:
            with self.subTest(items=items):
                state = json.loads(json.dumps(watch.state))
                state["quarantined_detail_tasks"] = items
                self.assertTrue(Watch(self.store, state).fatal)

    def test_unpinned_unknown_tasks_remain_isolated_and_valid_pins_remain_usable(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        pin = self.pinned_detail_failure(watch)
        self.assertFalse(Watch(self.store, json.loads(json.dumps(watch.state))).fatal)
        watch.state["quarantined_detail_tasks"] = [pin]
        resumed = Watch(self.store, watch.state, minimum_poll=0, maximum_poll=0)
        self.assertFalse(resumed.fatal)
        new_pin = self.pinned_detail_failure(resumed, "~02")
        self.assertNotEqual(pin["id"], new_pin["id"])
        restarted = Watch(self.store, resumed.state)
        self.assertFalse(restarted.fatal)
        self.assertIsNone(restarted.candidate(new_pin["run_id"], "never-retry", "detail"))

    def test_unknown_backfill_is_isolated_and_existing_quarantine_pins_are_validated(self):
        watch = Watch(self.store)
        sources = [SOURCE.replace("&page=1", f"&category2_uid={key}&page=1") for key in (1, 2)]
        for source in sources:
            watch.backfill(source)
        role, task = watch.choose(2)
        error = "Hub lease acquisition outcome unknown"
        acquired = Acquisition()
        acquired.error = HTTPFailure(error, blocked=True, permanent=True)
        watch.accept(role, task, acquired)
        state = deepcopy(watch.state)
        self.assertFalse(Watch(self.store, deepcopy(state)).fatal)
        pin = dict(
            self.store.db.execute(
                "SELECT t.id,t.run_id,t.status,t.error,t.attempts,t.kind,r.platform,r.scope "
                "FROM tasks t JOIN runs r ON r.id=t.run_id WHERE t.id=?",
                (task["id"],),
            ).fetchone()
        )
        state["quarantined_backfill_tasks"] = [{**pin, "attempts": pin["attempts"] + 1}]
        self.assertTrue(Watch(self.store, deepcopy(state)).fatal)
        with self.store.db:
            self.store.db.execute(
                "UPDATE tasks SET error=? WHERE id=?", ("Browser challenge", pin["id"])
            )
        state["quarantined_backfill_tasks"] = [{**pin, "error": "Browser challenge"}]
        self.assertTrue(Watch(self.store, deepcopy(state)).fatal)
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET error=? WHERE id=?", (error, pin["id"]))
        state["quarantined_backfill_tasks"] = [pin]
        restarted = Watch(self.store, state)
        self.assertFalse(restarted.fatal)
        self.assertEqual("unresolved", restarted.state["partitions"][sources[0]]["status"])
        self.assertIsNone(restarted.candidate(pin["run_id"], "never-retry"))
        self.assertEqual(sources[1], restarted.choose(2)[1]["url"])
        saved = self.store.db.execute(
            "SELECT status,error,attempts FROM tasks WHERE id=?", (pin["id"],)
        ).fetchone()
        self.assertEqual(("blocked", error, 1), tuple(saved))
        with self.store.db:
            self.store.db.execute(
                "INSERT INTO tasks(run_id,url,kind,status,error) VALUES(?,?,'listing','blocked',?)",
                (pin["run_id"], sources[0].replace("page=1", "page=2"), error),
            )
        self.assertFalse(Watch(self.store, deepcopy(state)).fatal)

    def test_pre_submit_refusals_defer_without_losing_error_source_or_attempts(self):
        from unittest.mock import patch

        reasons = (
            "Solver failed: SolverAdmissionBlocked",
            "Solver failed: SolverSubmissionWindowTooShort",
        )
        now = [1000.0]
        for index, reason in enumerate(reasons):
            with self.subTest(reason=reason), patch("fl_curiosity.store.time.time", lambda: now[0]):
                watch = Watch(self.store, clock=lambda: now[0])
                self.head(watch, [f"~0{index + 1}"], next_page=False)
                role, task = watch.choose(1)
                with self.store.db:
                    self.store.db.execute("UPDATE tasks SET attempts=4 WHERE id=?", (task["id"],))
                failed = Acquisition()
                failed.error = HTTPFailure(
                    reason,
                    body=b"original challenge response",
                    status_code=403,
                    blocked=True,
                    permanent=True,
                )
                watch.accept(role, task, failed)
                self.assertFalse(watch.fatal)
                saved = dict(
                    self.store.db.execute(
                        "SELECT * FROM tasks WHERE id=?", (task["id"],)
                    ).fetchone()
                )
                self.assertEqual("pending", saved["status"])
                self.assertEqual(reason, saved["error"])
                self.assertEqual(4, saved["attempts"])
                self.assertGreaterEqual(saved["ready_at"], now[0] + 60)
                response = tuple(
                    self.store.db.execute(
                        "SELECT * FROM responses WHERE task_id=?", (task["id"],)
                    ).fetchone()
                )
                self.assertEqual(b"original challenge response", response[-1])
                resumed = Watch(
                    self.store, json.loads(json.dumps(watch.state)), clock=lambda: now[0]
                )
                self.assertFalse(resumed.fatal)
                self.assertIsNone(resumed.choose(1))
                self.assertEqual(
                    saved,
                    dict(
                        self.store.db.execute(
                            "SELECT * FROM tasks WHERE id=?", (task["id"],)
                        ).fetchone()
                    ),
                )
                now[0] = saved["ready_at"]
                selected = resumed.choose(1)
                self.assertIsNotNone(selected)
                retried = selected[1]
                self.assertEqual(task["id"], retried["id"])
                self.assertEqual(5, retried["attempts"])
                self.assertEqual(reason, retried["error"])
                self.assertEqual(saved["ready_at"], retried["ready_at"])
                self.assertEqual(
                    response,
                    tuple(
                        self.store.db.execute(
                            "SELECT * FROM responses WHERE task_id=?", (task["id"],)
                        ).fetchone()
                    ),
                )

    def test_pre_submit_refusals_leave_ip_failure_count_and_due_unchanged(self):
        from unittest.mock import patch
        from fl_curiosity.transport import HubTransport
        from fl_curiosity.upwork.polite import PoliteTransport

        for reason in (
            "Solver failed: SolverAdmissionBlocked",
            "Solver failed: SolverSubmissionWindowTooShort",
        ):
            with self.subTest(reason=reason):
                gate = RateGate(threading.Event(), clock=lambda: 1000)
                gate.reserve("192.0.2.1")
                gate.outcome("192.0.2.1", HTTPFailure("HTTP 503"))
                before = deepcopy(gate.state)
                transport = PoliteTransport(("www.upwork.com",), gate=gate, hub=object())
                transport.route = dict(session_report=dict(exit_ip="192.0.2.1"))
                failure = HTTPFailure(reason, blocked=True, permanent=True)
                with patch.object(HubTransport, "get", side_effect=failure):
                    with self.assertRaises(HTTPFailure) as caught:
                        transport.get(SOURCE)
                self.assertIs(failure, caught.exception)
                self.assertEqual(before, gate.state)
                self.assertGreater(gate.reserve("192.0.2.1"), 0)

    def test_pre_submit_refusal_matching_does_not_allow_unknown_or_extended_reasons(self):
        from fl_curiosity.upwork.details import retryable_saved_error
        from fl_curiosity.upwork.watch import retryable

        for reason in (
            "Solver failed: SolverUnsettled",
            "Solver failed: ResourceSessionError",
            "Solver failed: SolverAdmissionBlocked private diagnostics",
            "Solver failed: SolverSubmissionWindowTooShortSuffix",
        ):
            with self.subTest(reason=reason):
                self.assertFalse(retryable_saved_error(reason))
                self.assertFalse(retryable(HTTPFailure(reason, blocked=True, permanent=True)))

    def test_shared_ip_capacity_is_a_no_lease_handoff_not_an_unknown_post(self):
        import io
        from urllib.error import HTTPError
        from unittest.mock import Mock
        from fl_curiosity.transport import HubLeaseUnavailable, HubTransport

        hub = Mock()
        hub.acquire.side_effect = HTTPError(
            "http://127.0.0.1:18889/v1/lease-requests",
            429,
            "busy",
            {},
            io.BytesIO(b'{"error":"domain_ip_busy"}'),
        )
        transport = HubTransport(("www.upwork.com",), hub=hub)
        with self.assertRaises(HubLeaseUnavailable):
            transport.get(SOURCE)
        self.assertIsNone(transport.route)
        hub.release.assert_not_called()

    def test_target_network_failure_is_deferred_without_stopping_other_jobs(self):
        from unittest.mock import patch
        from curl_cffi import requests
        from fl_curiosity.transport import HubTransport
        from fl_curiosity.upwork.polite import PoliteTransport

        gate = RateGate(threading.Event(), clock=lambda: 1000)
        transport = PoliteTransport(("www.upwork.com",), gate=gate, hub=object())
        transport.route = dict(session_report=dict(exit_ip="192.0.2.1"))
        with patch.object(
            HubTransport,
            "get",
            side_effect=requests.exceptions.RequestException("private diagnostics"),
        ):
            with self.assertRaisesRegex(HTTPFailure, "^Upwork target network failure$") as caught:
                transport.get(SOURCE)
        self.assertNotIn("private", str(caught.exception))
        self.assertEqual(gate.state["ips"]["192.0.2.1"]["failures"], 1)
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0, clock=lambda: 1000)
        role, task = watch.choose(0)
        acquired = Acquisition()
        acquired.error = caught.exception
        watch.accept(role, task, acquired)
        self.assertFalse(watch.fatal)
        row = self.store.db.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
        self.assertEqual(row["status"], "pending")
        self.assertGreaterEqual(row["ready_at"], 1060)
        self.assertFalse(Watch(self.store, watch.state).fatal)

    def test_target_error_after_solver_ready_does_not_repeat_solve(self):
        from unittest.mock import Mock, patch
        from curl_cffi import requests
        from fl_curiosity.tests.core.test_managed_transport import ADDRESS, HTTP
        from fl_curiosity.upwork.polite import PoliteTransport

        class TargetNetworkFailure(HTTP):
            def get(self, url, **options):
                response = super().get(url, **options)
                if url == SOURCE and self.targets == 2:
                    response.close()
                    raise requests.exceptions.RequestException("private")
                return response

        gate = RateGate(threading.Event(), per_ip=0, global_pause=0)
        gateway = Mock()
        gateway.create_session.return_value = {
            "session_id": "managed-test",
            "site": "upwork",
            "route": "fixture-provider",
            "exit_ip": ADDRESS,
            "expires_at": time.time() + 900,
            "proxy_url": "http://managed-test:pw@127.0.0.1:1234",
            "cookies": [],
            "user_agent": "Test",
        }
        gateway.check_session.return_value = {
            "action": "continue",
            "reason": "solved",
            "cookies": [{"name": "cf_clearance", "value": "ok", "domain": ".upwork.com"}],
            "user_agent": "Solved",
        }
        http = TargetNetworkFailure({"local_proxy_url": "http://managed-test:pw@127.0.0.1:1234"})
        with (
            patch("fl_curiosity.transport.requests.Session", return_value=http),
            PoliteTransport(
                ("www.upwork.com",),
                gate=gate,
                gateway=gateway,
                use_session=True,
                solve_challenges=True,
            ) as transport,
        ):
            with self.assertRaisesRegex(HTTPFailure, "^Upwork target network failure$"):
                transport.get(SOURCE)
            self.assertEqual(transport.solves, 1)
            self.assertEqual(gateway.check_session.call_count, 1)
            self.assertEqual(http.calls.count(SOURCE), 2)
            self.assertEqual(http.closed, 0)
            gateway.close_session.assert_not_called()
        gateway.close_session.assert_called_once_with("managed-test")
        self.assertEqual(http.closed, 1)

    def test_saved_target_network_failure_does_not_poison_detail_restart(self):
        from fl_curiosity.upwork.polite import TARGET_NETWORK_FAILURE

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        self.assertEqual(role, "detail")
        self.store.fail(task, TARGET_NETWORK_FAILURE)
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET status='failed' WHERE id=?", (task["id"],))
        resumed = Watch(self.store, watch.state, minimum_poll=0, maximum_poll=0)
        self.assertFalse(resumed.fatal)

    def test_crash_after_saved_transient_detail_failure_recovers_claim_without_reset(self):
        from unittest.mock import patch
        from fl_curiosity.upwork import parser
        from fl_curiosity.upwork.polite import ROUTE_BLOCKED, TARGET_NETWORK_FAILURE

        now = [1000.0]
        cases = (
            (ROUTE_BLOCKED, 403, True, True),
            (TARGET_NETWORK_FAILURE, 0, False, False),
            ("HTTP 503", 503, False, False),
        )
        for index, (message, status, blocked, permanent) in enumerate(cases):
            with (
                self.subTest(message=message),
                patch("fl_curiosity.store.time.time", lambda: now[0]),
            ):
                watch = Watch(self.store, minimum_poll=0, maximum_poll=0, clock=lambda: now[0])
                self.head(watch, [f"~0{index + 1}"], next_page=False)
                role, task = watch.choose(1)
                with self.store.db:
                    self.store.db.execute("UPDATE tasks SET attempts=3 WHERE id=?", (task["id"],))
                task = dict(
                    self.store.db.execute(
                        "SELECT * FROM tasks WHERE id=?", (task["id"],)
                    ).fetchone()
                )
                failed = Acquisition()
                failed.error = HTTPFailure(
                    message,
                    body=b"retained failure",
                    status_code=status,
                    blocked=blocked,
                    permanent=permanent,
                )
                # Simulate a crash after the queue commits, before Watch.accept requeues.
                self.assertFalse(save_task(self.store, parser, task, failed))
                saved = dict(
                    self.store.db.execute(
                        "SELECT * FROM tasks WHERE id=?", (task["id"],)
                    ).fetchone()
                )
                resumed = Watch(
                    self.store, watch.state, minimum_poll=0, maximum_poll=0, clock=lambda: now[0]
                )
                self.assertFalse(resumed.fatal)
                self.assertIsNone(resumed.choose(1))
                before_due = dict(
                    self.store.db.execute(
                        "SELECT * FROM tasks WHERE id=?", (task["id"],)
                    ).fetchone()
                )
                self.assertEqual(saved, before_due)
                now[0] = saved["ready_at"]
                selected = resumed.choose(1)
                self.assertIsNotNone(selected)
                self.assertEqual("detail", selected[0])
                claimed = selected[1]
                self.assertEqual(task["id"], claimed["id"])
                self.assertEqual(4, claimed["attempts"])
                self.assertEqual(message, claimed["error"])
                self.assertEqual(saved["ready_at"], claimed["ready_at"])
                self.assertEqual(
                    b"retained failure",
                    self.store.db.execute(
                        "SELECT body FROM responses WHERE task_id=?", (task["id"],)
                    ).fetchone()[0],
                )
                successful = Acquisition()
                successful.body, successful.status = b"detail", 200
                successful.page = Page(
                    [Record(f"~0{index + 1}", "job", "Job", task["url"], "Detail")], []
                )
                resumed.accept("detail", claimed, successful)

    def test_saved_retryable_head_failure_preserves_attempts_after_restart(self):
        from unittest.mock import patch
        from fl_curiosity.upwork import parser

        now = [1000.0]
        with patch("fl_curiosity.store.time.time", lambda: now[0]):
            watch = Watch(self.store, minimum_poll=0, maximum_poll=0, clock=lambda: now[0])
            _, task = watch.choose(0)
            with self.store.db:
                self.store.db.execute("UPDATE tasks SET attempts=3 WHERE id=?", (task["id"],))
            task = dict(
                self.store.db.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
            )
            failed = Acquisition()
            failed.error = HTTPFailure("HTTP 503", status_code=503)
            self.assertFalse(save_task(self.store, parser, task, failed))
            ready_at = self.store.db.execute(
                "SELECT ready_at FROM tasks WHERE id=?", (task["id"],)
            ).fetchone()[0]
            resumed = Watch(
                self.store, watch.state, minimum_poll=0, maximum_poll=0, clock=lambda: now[0]
            )
            self.assertFalse(resumed.fatal)
            self.assertIsNone(resumed.choose(0))
            now[0] = ready_at
            role, claimed = resumed.choose(0)
            self.assertEqual("head", role)
            self.assertEqual(task["id"], claimed["id"])
            self.assertEqual(4, claimed["attempts"])
            self.assertEqual("HTTP 503", claimed["error"])
            self.assertEqual(ready_at, claimed["ready_at"])

    def test_saved_nontransient_head_failures_stay_isolated_without_original_retry(self):
        for message in (
            "HTTP 403",
            "HTTP 5000",
            "HTTP 503 private diagnostics",
            "Solver failed: SolverUnsettled",
            "Solver failed: ResourceSessionError",
            "External endpoint required for solver",
            "Hub lease acquisition outcome unknown",
        ):
            with self.subTest(message=message):
                watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
                _, task = watch.choose(0)
                self.store.fail(task, message, blocked=True, permanent=True)
                restarted = Watch(self.store, watch.state)
                self.assertFalse(restarted.fatal)
                self.assertIsNone(restarted.state["head_run"])
                self.assertIsNone(restarted.choose(0))
                self.assertIsNone(restarted.candidate(task["run_id"], "never-retry"))
                saved = self.store.db.execute(
                    "SELECT status,error,attempts FROM tasks WHERE id=?", (task["id"],)
                ).fetchone()
                self.assertEqual(("blocked", message, 1), tuple(saved))

    def test_new_failure_reasons_are_exact_public_codes_without_server_text(self):
        from fl_curiosity.model import ParseError
        from fl_curiosity.transport import HubLeaseUnavailable
        from fl_curiosity.upwork.observations import safe_reason

        for error, code in (
            (HubLeaseUnavailable(), "hub_lease_temporarily_unavailable"),
            (
                HTTPFailure("Upwork Cloudflare route blocked", status_code=403),
                "upwork_cloudflare_route_blocked",
            ),
            (
                HTTPFailure("upwork_job_private_listing", status_code=403),
                "upwork_job_private_listing",
            ),
            (ParseError("upwork_job_private_listing"), "upwork_job_private_listing"),
            (HTTPFailure("Solver route network failure"), "solver_route_network_failure"),
            (
                HTTPFailure(
                    "Upwork Cloudflare route blocked secret-proxy-diagnostics", status_code=403
                ),
                "http_403",
            ),
        ):
            with self.subTest(code=code):
                self.assertEqual(safe_reason(error), code)

    def setUp(self):
        root = STATE_TESTS
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "orders.sqlite")
        self.addCleanup(self.store.close)

    def head(self, watch, ids, *, metadata=None, next_page=True, published_at=None):
        role, task = watch.choose(0)
        acquired = Acquisition()
        acquired.body, acquired.status = b"retained original source", 200
        records = [
            Record(i, "job", "Job", "https://www.upwork.com/jobs/" + i, "Brief") for i in ids
        ]
        for record in records:
            record.published_at = published_at
        if records and metadata:
            records[0].data["search_page"] = metadata
        acquired.page = Page(
            records, [Request(SOURCE.replace("page=1", "page=2"))] if next_page else []
        )
        watch.accept(role, task, acquired)
        return task

    def legacy_partition(self, watch, number, *, has_next=True, body=None):
        source = SOURCE.replace("&page=1", f"&category2_uid={number}&page=1")
        watch.backfill(source)
        partition = watch.state["partitions"][source]
        task = self.store.claim(partition["run"], "legacy")
        identity = f"~0{number}"
        next_url = source.replace("page=1", "page=2")
        if body is None:
            markup = (
                f'<main><article><h2><a href="/jobs/{identity}">Job</a></h2>'
                '<p data-test="job-description">Brief</p></article></main>'
            )
            if has_next:
                markup += f'<a data-test="next-page" href="{html.escape(next_url)}"></a>'
            body = markup.encode()
        page = Page(
            [Record(identity, "job", "Job", "https://www.upwork.com/jobs/" + identity, "Brief")], []
        )
        self.store.finish(task, page, body, follow=False)
        self.store.summary(partition["run"])
        partition.update(status="exhausted", pages=1, reported_total=20, capped=True)
        watch.state.pop("pagination_revision", None)
        return source, task, body

    def test_legacy_exhausted_partition_recovers_next_page_once_without_changing_source(self):
        watch = Watch(self.store)
        source, original, body = self.legacy_partition(watch, 1)
        legacy = deepcopy(watch.state)
        old_task = dict(
            self.store.db.execute("SELECT * FROM tasks WHERE id=?", (original["id"],)).fetchone()
        )
        old_response = tuple(
            self.store.db.execute(
                "SELECT * FROM responses WHERE task_id=?", (original["id"],)
            ).fetchone()
        )
        old_observations = list(
            self.store.db.execute("SELECT * FROM observations WHERE task_id=?", (original["id"],))
        )
        resumed = Watch(self.store, deepcopy(legacy))
        self.assertEqual("pending", resumed.state["partitions"][source]["status"])
        self.assertEqual(1, resumed.state["pagination_revision"])
        following = dict(
            self.store.db.execute(
                "SELECT * FROM tasks WHERE run_id=? AND id!=?", (original["run_id"], original["id"])
            ).fetchone()
        )
        self.assertEqual(source.replace("page=1", "page=2"), following["url"])
        self.assertEqual("listing", following["kind"])
        # Reopen the old JSON after the SQL transaction committed but before checkpoint publication.
        repeated = Watch(self.store, deepcopy(legacy))
        self.assertEqual(
            2,
            self.store.db.execute(
                "SELECT count(*) FROM tasks WHERE run_id=?", (original["run_id"],)
            ).fetchone()[0],
        )
        self.assertEqual(
            following,
            dict(
                self.store.db.execute(
                    "SELECT * FROM tasks WHERE id=?", (following["id"],)
                ).fetchone()
            ),
        )
        claimed = repeated.candidate(original["run_id"], "restored")
        self.assertEqual(following["id"], claimed["id"])
        self.assertEqual(following["url"], claimed["url"])
        self.assertEqual(1, claimed["attempts"])
        self.assertEqual(
            old_task,
            dict(
                self.store.db.execute(
                    "SELECT * FROM tasks WHERE id=?", (original["id"],)
                ).fetchone()
            ),
        )
        self.assertEqual(
            old_response,
            tuple(
                self.store.db.execute(
                    "SELECT * FROM responses WHERE task_id=?", (original["id"],)
                ).fetchone()
            ),
        )
        self.assertEqual(
            old_observations,
            list(
                self.store.db.execute(
                    "SELECT * FROM observations WHERE task_id=?", (original["id"],)
                )
            ),
        )
        self.assertEqual(body, old_response[-1])

    def test_legacy_last_page_and_partitioned_parent_do_not_reopen(self):
        watch = Watch(self.store)
        last_source, last, _ = self.legacy_partition(watch, 1, has_next=False)
        parent_source, parent, _ = self.legacy_partition(watch, 2)
        watch.state["partitions"][parent_source]["status"] = "partitioned"
        resumed = Watch(self.store, watch.state)
        self.assertEqual(1, resumed.state["pagination_revision"])
        self.assertEqual("exhausted", resumed.state["partitions"][last_source]["status"])
        self.assertEqual("partitioned", resumed.state["partitions"][parent_source]["status"])
        for task in (last, parent):
            self.assertEqual(
                1,
                self.store.db.execute(
                    "SELECT count(*) FROM tasks WHERE run_id=?", (task["run_id"],)
                ).fetchone()[0],
            )

    def test_legacy_pagination_bad_hash_or_parse_rolls_back_whole_batch(self):
        from fl_curiosity.model import ParseError
        from unittest.mock import patch

        for failure in ("hash", "parse"):
            store = Store(Path(self.tmp.name) / (failure + ".sqlite"))
            self.addCleanup(store.close)
            with self.subTest(failure=failure), patch.object(self, "store", store):
                watch = Watch(self.store)
                first_source, first, _ = self.legacy_partition(watch, 1 if failure == "hash" else 3)
                second_source, second, _ = self.legacy_partition(
                    watch,
                    2 if failure == "hash" else 4,
                    body=b"unknown source" if failure == "parse" else None,
                )
                if failure == "hash":
                    with self.store.db:
                        self.store.db.execute(
                            "UPDATE responses SET sha256=? WHERE task_id=?",
                            ("0" * 64, second["id"]),
                        )
                state = deepcopy(watch.state)
                with self.assertRaises((ValueError, ParseError)):
                    Watch(self.store, state)
                self.assertNotIn("pagination_revision", state)
                for task, source in ((first, first_source), (second, second_source)):
                    self.assertEqual(
                        1,
                        self.store.db.execute(
                            "SELECT count(*) FROM tasks WHERE run_id=?", (task["run_id"],)
                        ).fetchone()[0],
                    )
                    self.assertEqual("exhausted", state["partitions"][source]["status"])

    def test_legacy_pagination_recovers_without_replaying_unknown_head(self):
        watch = Watch(self.store)
        source, original, _ = self.legacy_partition(watch, 1)
        _, unknown = watch.choose(0)
        self.store.fail(unknown, "Solver failed: SolverUnsettled", blocked=True, permanent=True)
        before = self.store.db.execute(
            "SELECT count(*) FROM tasks WHERE kind='listing'"
        ).fetchone()[0]
        resumed = Watch(self.store, watch.state)
        self.assertFalse(resumed.fatal)
        self.assertIn("pagination_revision", resumed.state)
        self.assertEqual("pending", resumed.state["partitions"][source]["status"])
        self.assertIsNone(resumed.candidate(unknown["run_id"], "never-retry"))
        self.assertEqual(
            before + 1,
            self.store.db.execute("SELECT count(*) FROM tasks WHERE kind='listing'").fetchone()[0],
        )

    def test_head_commit_immediately_seeds_details_before_background(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01", "~02"])
        role, task = watch.choose(1)
        self.assertEqual("detail", role)
        self.assertEqual(2, self.store.db.execute("SELECT count(*) FROM records").fetchone()[0])
        self.assertTrue(watch.state["partitions"])
        self.assertEqual("head", watch.choose(0)[0])
        # A slow detail owns a separate task; it does not occupy the head lane.
        self.assertEqual(
            "running",
            self.store.db.execute("SELECT status FROM tasks WHERE id=?", (task["id"],)).fetchone()[
                0
            ],
        )

    def test_new_gap_preempts_old_sweep_without_changing_its_live_claim(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        self.head(watch, ["~02"])
        role, old = watch.choose(1)
        before = dict(
            self.store.db.execute("SELECT * FROM tasks WHERE id=?", (old["id"],)).fetchone()
        )
        middle_head = self.head(watch, ["~03"])
        newest_head = self.head(watch, ["~04"])
        newest = deepcopy(watch.state["sweep"])
        self.assertNotEqual(old["run_id"], newest["run"])
        self.assertEqual(["~03"], newest["boundary"])
        self.assertEqual(
            [["~02"], ["~01"]],
            [sweep["boundary"] for sweep in watch.state["deferred_sweeps"]],
        )
        self.assertEqual(
            before,
            dict(self.store.db.execute("SELECT * FROM tasks WHERE id=?", (old["id"],)).fetchone()),
        )
        for head in (middle_head, newest_head):
            self.assertEqual(
                1,
                self.store.db.execute(
                    "SELECT count(*) FROM runs WHERE scope=?", ("global_catchup:" + head["run_id"],)
                ).fetchone()[0],
            )
        overlap = Acquisition()
        overlap.body, overlap.status = b"old response", 200
        overlap.page = Page(
            [Record("~01", "job", "Job", "https://www.upwork.com/jobs/~01")],
            [Request(SOURCE.replace("page=1", "page=3"))],
        )
        watch.accept(role, old, overlap)
        self.assertEqual(newest, watch.state["sweep"])
        self.assertEqual(
            1,
            self.store.db.execute(
                "SELECT count(*) FROM tasks WHERE run_id=?", (old["run_id"],)
            ).fetchone()[0],
        )
        self.assertEqual(
            b"old response",
            self.store.db.execute(
                "SELECT body FROM responses WHERE task_id=?", (old["id"],)
            ).fetchone()[0],
        )
        self.assertEqual(newest["run"], watch.choose(1)[1]["run_id"])

    def test_old_sweep_response_uses_its_own_boundary_and_keeps_continuation(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        self.head(watch, ["~02"])
        role, old = watch.choose(1)
        self.head(watch, ["~03"])
        newest_run = watch.state["sweep"]["run"]
        self.assertNotEqual(old["run_id"], newest_run)
        page = Acquisition()
        page.body, page.status = b"older independent response", 200
        page.page = Page(
            [Record("~02", "job", "Job", "https://www.upwork.com/jobs/~02")],
            [Request(SOURCE.replace("page=1", "page=3"))],
        )
        watch.accept(role, old, page)
        continuation = self.store.db.execute(
            "SELECT * FROM tasks WHERE run_id=? AND url=?",
            (old["run_id"], SOURCE.replace("page=1", "page=3")),
        ).fetchone()
        self.assertIsNotNone(continuation)
        self.assertEqual("pending", continuation["status"])
        role, newest = watch.choose(1)
        self.assertEqual(newest_run, newest["run_id"])
        watch.accept(role, newest, page)
        self.assertEqual(old["run_id"], watch.state["sweep"]["run"])
        self.assertEqual(continuation["id"], watch.choose(1)[1]["id"])

    def test_gap_head_commit_recovery_keeps_old_claim_and_reuses_completed_new_scope(self):
        from fl_curiosity.upwork import parser

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        self.head(watch, ["~02"])
        _, old = watch.choose(1)
        before = dict(
            self.store.db.execute("SELECT * FROM tasks WHERE id=?", (old["id"],)).fetchone()
        )
        _, head = watch.choose(0)
        checkpoint = deepcopy(watch.state)
        body = (
            '<main><article><a href="/jobs/~03">Job</a></article></main>'
            '<a data-test="next-page" href="'
            + html.escape(SOURCE.replace("page=1", "page=2"))
            + '"></a>'
        ).encode()
        acquired = Acquisition()
        acquired.body, acquired.status = body, 200
        acquired.page = parser.parse(body, SOURCE, "listing")
        self.assertTrue(
            save_task(self.store, parser, head, acquired, followup_policy=lambda *_: [])
        )
        resumed = Watch(self.store, deepcopy(checkpoint), minimum_poll=0, maximum_poll=0)
        newest = resumed.state["sweep"]
        self.assertNotEqual(old["run_id"], newest["run"])
        self.assertEqual(["~02"], newest["boundary"])
        repeated = Watch(self.store, deepcopy(checkpoint), minimum_poll=0, maximum_poll=0)
        self.assertEqual(newest, repeated.state["sweep"])
        self.assertEqual(
            1,
            self.store.db.execute(
                "SELECT count(*) FROM runs WHERE scope=?", ("global_catchup:" + head["run_id"],)
            ).fetchone()[0],
        )
        role, task = resumed.choose(1)
        complete = Acquisition()
        complete.body, complete.status = b"overlap", 200
        complete.page = Page([Record("~02", "job", "Job", "https://www.upwork.com/jobs/~02")], [])
        resumed.accept(role, task, complete)
        after_commit = Watch(self.store, deepcopy(checkpoint), minimum_poll=0, maximum_poll=0)
        self.assertEqual(old["run_id"], after_commit.state["sweep"]["run"])
        self.assertEqual(
            "done",
            self.store.db.execute("SELECT status FROM tasks WHERE id=?", (task["id"],)).fetchone()[
                0
            ],
        )
        self.assertEqual(
            before,
            dict(self.store.db.execute("SELECT * FROM tasks WHERE id=?", (old["id"],)).fetchone()),
        )

    def test_deferred_sweep_failure_recovery_keeps_new_sweep_and_storage_fatal(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        self.head(watch, ["~02"])
        _, old = watch.choose(1)
        self.head(watch, ["~03"])
        newest = deepcopy(watch.state["sweep"])
        self.assertNotEqual(old["run_id"], newest["run"])
        self.store.fail(old, "Hub lease acquisition outcome unknown", blocked=True, permanent=True)
        restarted = Watch(self.store, deepcopy(watch.state), minimum_poll=0, maximum_poll=0)
        self.assertFalse(restarted.fatal)
        self.assertEqual(newest, restarted.state["sweep"])
        self.assertEqual([], restarted.state["deferred_sweeps"])
        self.head(restarted, ["~04"])
        new = self.store.claim(newest["run"], "storage-case")
        self.store.fail(new, "IntegrityError")
        self.assertEqual(
            "pending",
            self.store.db.execute("SELECT status FROM tasks WHERE id=?", (new["id"],)).fetchone()[
                0
            ],
        )
        self.assertTrue(Watch(self.store, deepcopy(restarted.state)).fatal)

    def test_ready_old_sweep_can_continue_while_new_gap_waits_for_its_due_time(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        self.head(watch, ["~02"])
        old = deepcopy(watch.state["sweep"])
        self.head(watch, ["~03"])
        newest = deepcopy(watch.state["sweep"])
        with self.store.db:
            self.store.db.execute(
                "UPDATE tasks SET ready_at=? WHERE run_id=?", (time.time() + 3600, newest["run"])
            )
        role, task = watch.choose(1)
        self.assertEqual("catchup", role)
        self.assertEqual(old["run"], task["run_id"])
        self.assertEqual(newest, watch.state["sweep"])

    def test_subsequent_sweep_reads_overlap_then_stops(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        self.head(watch, ["~02"])
        role, task = watch.choose(1)
        self.assertEqual("catchup", role)
        result = Acquisition()
        result.body = b"overlap"
        result.status = 200
        result.page = Page(
            [Record("~01", "job", "Job", "https://www.upwork.com/jobs/~01", "Brief")],
            [Request(SOURCE.replace("page=1", "page=3"))],
        )
        watch.accept(role, task, result)
        self.assertIsNone(watch.state["sweep"])

    def test_overlapping_head_window_needs_no_catchup_page(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, [f"~0{index}" for index in range(10)])
        self.head(watch, ["~010", "~011", "~012"] + [f"~0{index}" for index in range(7)])
        self.assertIsNone(watch.state["sweep"])
        self.assertEqual(
            0,
            self.store.db.execute(
                "SELECT count(*) FROM runs WHERE scope='global_catchup' OR scope LIKE 'global_catchup:%'"
            ).fetchone()[0],
        )

    def test_poll_targets_sixty_percent_of_declared_page_and_smooths_slowdown(self):
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        watch.state["poll_interval"] = 60
        self.head(
            watch,
            [f"~{index:03}" for index in range(20)],
            metadata={"per_page": 20},
            next_page=False,
        )
        now[0] += 60
        self.head(
            watch,
            [f"~{index:03}" for index in range(18, 38)],
            metadata={"per_page": 20},
            next_page=False,
        )
        self.assertAlmostEqual(0.3, watch.state["head_arrival_rate_per_second"])
        self.assertAlmostEqual(40, watch.state["poll_interval"])
        now[0] += 40
        self.head(
            watch,
            [f"~{index:03}" for index in range(20, 40)],
            metadata={"per_page": 20},
            next_page=False,
        )
        self.assertAlmostEqual(0.175, watch.state["head_arrival_rate_per_second"])
        self.assertAlmostEqual(50, watch.state["poll_interval"])

    def test_empty_arrival_grows_pause_by_at_most_quarter_to_maximum(self):
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        self.head(watch, ["~01"], next_page=False)
        for _ in range(10):
            previous = watch.state["poll_interval"]
            now[0] += previous
            self.head(watch, ["~01"], next_page=False)
            self.assertGreaterEqual(watch.state["poll_interval"], previous)
            self.assertLessEqual(watch.state["poll_interval"], previous * 1.25)
            self.assertLessEqual(watch.state["poll_interval"], 60)
        self.assertEqual(60, watch.state["poll_interval"])
        self.assertEqual(0, watch.state["head_arrival_rate_per_second"])

    def test_full_window_replacement_keeps_rate_lower_bound_and_halves_pause(self):
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        watch.state["poll_interval"] = 60
        self.head(watch, [f"~{index:03}" for index in range(10)])
        now[0] += 60
        self.head(watch, [f"~{index:03}" for index in range(10, 20)])
        self.assertIsNotNone(watch.state["sweep"])
        self.assertGreaterEqual(watch.state["head_arrival_rate_per_second"], 10 / 60)
        self.assertLessEqual(watch.state["poll_interval"], 30)
        now[0] += watch.state["poll_interval"]
        self.head(watch, [f"~{index:03}" for index in range(20, 30)])
        self.assertGreaterEqual(watch.state["head_arrival_rate_per_second"], 10 / 30)
        self.assertEqual(15, watch.state["poll_interval"])

    def test_rate_uses_head_arrivals_even_when_ids_already_exist_in_database(self):
        run = self.store.start("upwork", SOURCE, fresh=True)
        seed = self.store.claim(run, "known")
        records = [
            Record(f"~{index:03}", "job", "Job", f"https://www.upwork.com/jobs/~{index:03}")
            for index in range(10, 20)
        ]
        self.store.finish(seed, Page(records, []), b"previously observed")
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        watch.state["poll_interval"] = 60
        self.head(watch, [f"~{index:03}" for index in range(10)], next_page=False)
        now[0] += 60
        self.head(watch, [f"~{index:03}" for index in range(9, 19)], next_page=False)
        self.assertEqual(0, watch.state["new_jobs_last_head"])
        self.assertAlmostEqual(0.15, watch.state["head_arrival_rate_per_second"])
        self.assertAlmostEqual(40, watch.state["poll_interval"])

    def test_arrival_statistics_survive_restart_without_new_public_fields(self):
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        watch.state["poll_interval"] = 60
        self.head(watch, [f"~{index:03}" for index in range(10)], next_page=False)
        now[0] += 60
        ids = [f"~{index:03}" for index in range(9, 19)]
        self.head(watch, ids, next_page=False)
        saved = json.loads(json.dumps(watch.state))
        resumed = Watch(self.store, saved, clock=lambda: now[0])
        self.assertAlmostEqual(0.15, resumed.state["head_arrival_rate_per_second"])
        now[0] += resumed.state["poll_interval"]
        self.head(resumed, ids, next_page=False)
        self.assertAlmostEqual(0.075, resumed.state["head_arrival_rate_per_second"])
        self.assertAlmostEqual(50, resumed.state["poll_interval"])
        self.assertNotIn("head_arrival_rate_per_second", resumed.result())

    def test_current_head_request_duration_reduces_following_pause(self):
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        watch.state["poll_interval"] = 60
        self.head(watch, [f"~{index:03}" for index in range(10)], next_page=False)
        now[0] += 60
        role, task = watch.choose(0)
        now[0] += 30
        result = Acquisition()
        result.body, result.status = b"slow head", 200
        result.page = Page(
            [
                Record(f"~{index:03}", "job", "Job", f"https://www.upwork.com/jobs/~{index:03}")
                for index in range(9, 19)
            ],
            [],
        )
        watch.accept(role, task, result)
        self.assertAlmostEqual(0.1, watch.state["head_arrival_rate_per_second"])
        self.assertAlmostEqual(30, watch.state["poll_interval"])
        self.assertAlmostEqual(now[0] + 30, watch.state["head_due"])

    def test_failed_head_does_not_count_as_zero_arrivals(self):
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        watch.state["poll_interval"] = 60
        self.head(watch, [f"~{index:03}" for index in range(10)], next_page=False)
        now[0] += 60
        self.head(watch, [f"~{index:03}" for index in range(9, 19)], next_page=False)
        measured = {
            key: watch.state[key]
            for key in (
                "last_head_at",
                "last_head_ids",
                "head_arrival_rate_per_second",
                "poll_interval",
            )
        }
        now[0] += watch.state["poll_interval"]
        role, task = watch.choose(0)
        failed = Acquisition()
        failed.error = HTTPFailure("HTTP 503", status_code=503)
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        self.assertEqual(measured, {key: watch.state[key] for key in measured})

    def test_poll_adapts_to_new_ids_and_latency_uses_explicit_publication_only(self):
        import time
        from datetime import datetime, timezone

        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        published = datetime.fromtimestamp(now[0] - 30, timezone.utc).isoformat()
        self.head(watch, ["~01"], next_page=False, published_at=published)
        self.assertAlmostEqual(30, watch.result()["max_publication_to_detection_seconds"], places=3)
        self.assertEqual(15, watch.state["poll_interval"])
        now[0] += 16
        self.head(watch, ["~01"], next_page=False, published_at=published)
        self.assertGreater(watch.state["poll_interval"], 15)
        self.assertIsNone(watch.result()["max_publication_to_detection_seconds"])
        now[0] += 60
        self.head(watch, ["~02"], next_page=False)
        self.assertGreater(watch.state["poll_interval"], 15)
        self.assertEqual(0, watch.result()["publication_lag_samples"])

    def test_capped_routes_split_only_observed_categories_subcategories_and_facets(self):
        info = dict(
            categories=[dict(value="12", children=[dict(value="34")])],
            split_options=dict(t=["0", "1"], contractor_tier=["1", "2", "3"]),
        )
        category = partition_sources(SOURCE, info)[0]
        child = partition_sources(category, info)[0]
        types = partition_sources(child, info)
        tiers = partition_sources(types[0], info)
        self.assertIn("category2_uid=12", category)
        self.assertIn("subcategory2_uid=34", child)
        self.assertEqual(2, len(types))
        self.assertEqual(3, len(tiers))
        self.assertEqual([], partition_sources(tiers[0], info))

    def test_unknown_paid_outcome_keeps_original_attempt_and_allows_independent_head(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HTTPFailure(
            "Solver failed: SolverUnsettled",
            body=b"retained unknown challenge",
            status_code=403,
            blocked=True,
            permanent=True,
        )
        watch.accept(role, task, failed)
        calls = []

        class Transport:
            solves = 0

            def get(self, url):
                calls.append(url)
                return b'<main><article><a href="/jobs/~02">Job</a></article></main>', 200, url

            def close(self):
                pass

        result = run_watch(self.store, Transport, state=watch.state, workers=2, max_requests=1)
        self.assertFalse(result["fatal"])
        self.assertEqual([SOURCE], calls)
        saved = self.store.db.execute(
            "SELECT t.status,t.error,t.attempts,r.body FROM tasks t "
            "JOIN responses r ON r.task_id=t.id WHERE t.id=?",
            (task["id"],),
        ).fetchone()
        self.assertEqual(
            ("blocked", "Solver failed: SolverUnsettled", 1, b"retained unknown challenge"),
            tuple(saved),
        )

    def test_unknown_hub_acquisition_keeps_no_response_and_other_detail_is_saved(self):
        watch = Watch(self.store)
        self.head(watch, ["~01", "~02"], next_page=False)
        watch.state["head_due"] = time.time() + 3600
        calls = []
        reason = "Hub lease acquisition outcome unknown"

        class Transport:
            solves = 0

            def get(self, url):
                calls.append(url)
                if len(calls) == 1:
                    raise HTTPFailure(reason, blocked=True, permanent=True)
                body = (
                    '<script type="application/ld+json">'
                    + json.dumps(
                        {
                            "@type": "JobPosting",
                            "url": url,
                            "title": "Job",
                            "description": "Full description",
                        }
                    )
                    + "</script>"
                )
                return body.encode(), 200, url

            def close(self):
                pass

        result = run_watch(self.store, Transport, state=watch.state, workers=2, max_requests=2)
        self.assertFalse(result["fatal"])
        self.assertEqual(1, result["detailed_jobs"])
        self.assertEqual(2, len(set(calls)))
        failed = dict(
            self.store.db.execute(
                "SELECT * FROM tasks WHERE url=? AND kind='detail'", (calls[0],)
            ).fetchone()
        )
        self.assertEqual(
            ("blocked", reason, 1), (failed["status"], failed["error"], failed["attempts"])
        )
        self.assertIsNone(
            self.store.db.execute(
                "SELECT 1 FROM responses WHERE task_id=?", (failed["id"],)
            ).fetchone()
        )
        saved = json.loads(
            self.store.db.execute(
                "SELECT data_json FROM records WHERE url=?", (calls[1],)
            ).fetchone()[0]
        )
        self.assertEqual("detail", saved["capture_kind"])
        restarted = Watch(self.store, deepcopy(watch.state))
        self.assertFalse(restarted.fatal)
        self.assertIsNone(restarted.choose(1))
        self.assertIsNone(restarted.candidate(failed["run_id"], "never-retry", "detail"))
        self.assertEqual(
            failed,
            dict(
                self.store.db.execute("SELECT * FROM tasks WHERE id=?", (failed["id"],)).fetchone()
            ),
        )

    def test_failure_to_persist_task_error_propagates_instead_of_isolating(self):
        from unittest.mock import patch
        import sqlite3

        watch = Watch(self.store)
        role, task = watch.choose(0)
        failed = Acquisition()
        failed.error = HTTPFailure(
            "Hub lease acquisition outcome unknown", blocked=True, permanent=True
        )
        with (
            patch.object(self.store, "fail", side_effect=sqlite3.OperationalError("write failed")),
            self.assertRaisesRegex(sqlite3.OperationalError, "write failed"),
        ):
            watch.accept(role, task, failed)
        saved = self.store.db.execute(
            "SELECT status,error FROM tasks WHERE id=?", (task["id"],)
        ).fetchone()
        self.assertEqual(("running", None), tuple(saved))

    def test_failed_page_commit_stops_and_remains_fatal_before_restart_admission(self):
        from unittest.mock import patch
        import sqlite3

        watch = Watch(self.store)
        role, task = watch.choose(0)
        acquired = Acquisition()
        acquired.body, acquired.status = b"original page", 200
        acquired.page = Page(
            [Record("~01", "job", "Job", "https://www.upwork.com/jobs/~01", "Brief")], []
        )
        with patch.object(
            self.store, "finish", side_effect=sqlite3.IntegrityError("controlled commit failure")
        ):
            watch.accept(role, task, acquired)
        self.assertTrue(watch.fatal)
        saved = self.store.db.execute(
            "SELECT status,error,attempts FROM tasks WHERE id=?", (task["id"],)
        ).fetchone()
        self.assertEqual(("pending", "IntegrityError", 1), tuple(saved))
        checkpoint = deepcopy(watch.state)
        self.assertTrue(Watch(self.store, checkpoint).fatal)
        calls = []
        result = run_watch(
            self.store, lambda: calls.append(True), state=checkpoint, workers=2, max_requests=1
        )
        self.assertTrue(result["fatal"])
        self.assertEqual([], calls)

    def test_unresolved_attempt_preserves_failed_head_and_opens_independent_poll(self):
        watch = Watch(self.store, minimum_poll=15, maximum_poll=60)
        role, first = watch.choose(0)
        checkpoint_before_failure = deepcopy(watch.state)
        acquired = Acquisition()
        reason = "Solver failed: SolverAttemptUnresolved"
        acquired.error = HTTPFailure(
            reason, body=b"original challenge", status_code=403, blocked=True, permanent=True
        )
        watch.accept(role, first, acquired)
        self.assertFalse(watch.fatal)
        self.assertIsNone(watch.state["head_run"])
        self.assertIsNone(watch.choose(0))
        self.assertEqual(0, watch.state["head_cycles"])

        restarted = Watch(self.store, checkpoint_before_failure)
        self.assertFalse(restarted.fatal)
        self.assertIsNone(restarted.state["head_run"])
        restarted.state["head_due"] = 0
        role, independent = restarted.choose(0)
        self.assertEqual("head", role)
        self.assertEqual(first["url"], independent["url"])
        self.assertNotEqual(first["id"], independent["id"])
        self.assertEqual(1, independent["attempts"])
        saved = self.store.db.execute(
            "SELECT t.status,t.error,t.attempts,r.body,r.status_code FROM tasks t "
            "JOIN responses r ON r.task_id=t.id WHERE t.id=?",
            (first["id"],),
        ).fetchone()
        self.assertEqual(("blocked", reason, 1, b"original challenge", 403), tuple(saved))

    def test_unresolved_detail_stays_blocked_while_independent_detail_is_claimed(self):
        from fl_curiosity.upwork.details import detail_queue

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01", "~02"], next_page=False)
        role, first = watch.choose(1)
        acquired = Acquisition()
        reason = "Solver failed: SolverAttemptUnresolved"
        acquired.error = HTTPFailure(reason, blocked=True, permanent=True)
        watch.accept(role, first, acquired)
        self.assertFalse(watch.fatal)
        run_ids, errors = detail_queue(self.store)
        self.assertEqual([], errors)
        self.assertNotIn(first["run_id"], run_ids)
        restarted = Watch(self.store, deepcopy(watch.state))
        self.assertFalse(restarted.fatal)
        role, independent = restarted.choose(1)
        self.assertEqual("detail", role)
        self.assertNotEqual(first["url"], independent["url"])
        self.assertEqual(
            ("blocked", reason, 1),
            tuple(
                self.store.db.execute(
                    "SELECT status,error,attempts FROM tasks WHERE id=?", (first["id"],)
                ).fetchone()
            ),
        )

    def test_unresolved_backfill_leaves_partition_incomplete_and_other_work_available(self):
        watch = Watch(self.store)
        sources = [SOURCE.replace("&page=1", f"&category2_uid={key}&page=1") for key in (1, 2)]
        for source in sources:
            watch.backfill(source)
        role, task = watch.choose(2)
        old_checkpoint = deepcopy(watch.state)
        acquired = Acquisition()
        acquired.error = HTTPFailure(
            "Solver failed: SolverAttemptUnresolved", blocked=True, permanent=True
        )
        watch.accept(role, task, acquired)
        self.assertFalse(watch.fatal)
        self.assertEqual("unresolved", watch.state["partitions"][sources[0]]["status"])
        restarted = Watch(self.store, old_checkpoint)
        self.assertFalse(restarted.fatal)
        self.assertEqual("unresolved", restarted.state["partitions"][sources[0]]["status"])
        self.assertFalse(restarted.result()["full_catalogue_complete"])
        self.assertEqual(sources[1], restarted.choose(2)[1]["url"])

    def test_unresolved_catchup_is_not_reopened_for_the_same_head_window(self):
        watch = Watch(self.store)
        watch.state["last_head_ids"] = ["~01"]
        followups = [Request(SOURCE.replace("page=1", "page=2"))]
        watch.start_catchup("first-head", ["~02"], followups)
        role, task = watch.choose(1)
        old_checkpoint = deepcopy(watch.state)
        acquired = Acquisition()
        acquired.error = HTTPFailure(
            "Solver failed: SolverAttemptUnresolved", blocked=True, permanent=True
        )
        watch.accept(role, task, acquired)
        self.assertFalse(watch.fatal)
        self.assertIsNone(watch.state["sweep"])
        restarted = Watch(self.store, old_checkpoint)
        restarted.start_catchup("first-head", ["~02"], followups)
        self.assertFalse(restarted.fatal)
        self.assertIsNone(restarted.state["sweep"])
        restarted.start_catchup("later-head", ["~03"], followups)
        self.assertNotEqual(task["run_id"], restarted.state["sweep"]["run"])

    def test_generic_solver_error_preserves_head_and_opens_delayed_independent_poll(self):
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        role, first = watch.choose(0)
        checkpoint_before_failure = deepcopy(watch.state)
        reason = "Solver failed: SolverError"
        failed = Acquisition()
        failed.error = HTTPFailure(
            reason, body=b"original challenge", status_code=403, blocked=True, permanent=True
        )
        watch.accept(role, first, failed)
        self.assertFalse(watch.fatal)
        self.assertIsNone(watch.state["head_run"])
        self.assertIsNone(watch.choose(0))
        self.assertEqual(0, watch.state["head_cycles"])

        restarted = Watch(self.store, checkpoint_before_failure, clock=lambda: now[0])
        self.assertFalse(restarted.fatal)
        self.assertIsNone(restarted.choose(0))
        now[0] = restarted.state["head_due"]
        role, independent = restarted.choose(0)
        self.assertEqual("head", role)
        self.assertEqual(first["url"], independent["url"])
        self.assertNotEqual(first["id"], independent["id"])
        self.assertEqual(1, independent["attempts"])
        saved = self.store.db.execute(
            "SELECT t.status,t.error,t.attempts,r.body,r.status_code FROM tasks t "
            "JOIN responses r ON r.task_id=t.id WHERE t.id=?",
            (first["id"],),
        ).fetchone()
        self.assertEqual(("blocked", reason, 1, b"original challenge", 403), tuple(saved))

    def test_generic_solver_error_allows_other_detail_to_save_in_same_live_loop(self):
        watch = Watch(self.store)
        self.head(watch, ["~01", "~02"], next_page=False)
        watch.state["head_due"] = time.time() + 3600
        calls = []
        closed = []
        reason = "Solver failed: SolverError"

        class Transport:
            solves = 0

            def get(self, url):
                calls.append(url)
                if len(calls) == 1:
                    raise HTTPFailure(
                        reason,
                        body=b"original detail challenge",
                        status_code=403,
                        blocked=True,
                        permanent=True,
                    )
                body = (
                    '<script type="application/ld+json">'
                    + json.dumps(
                        {
                            "@type": "JobPosting",
                            "url": url,
                            "title": "Job",
                            "description": "Full description",
                        }
                    )
                    + "</script>"
                )
                return body.encode(), 200, url

            def close(self):
                closed.append(True)

        result = run_watch(self.store, Transport, state=watch.state, workers=2, max_requests=2)
        self.assertFalse(result["fatal"])
        self.assertEqual(1, result["detailed_jobs"])
        self.assertEqual(2, len(set(calls)))
        self.assertEqual(2, len(closed))
        failed = self.store.db.execute(
            "SELECT t.status,t.error,t.attempts,r.body,r.status_code FROM tasks t "
            "JOIN responses r ON r.task_id=t.id WHERE t.url=? AND t.kind='detail'",
            (calls[0],),
        ).fetchone()
        self.assertEqual(("blocked", reason, 1, b"original detail challenge", 403), tuple(failed))
        saved = json.loads(
            self.store.db.execute(
                "SELECT data_json FROM records WHERE url=?", (calls[1],)
            ).fetchone()[0]
        )
        self.assertEqual("detail", saved["capture_kind"])
        restarted = Watch(self.store, deepcopy(watch.state))
        self.assertFalse(restarted.fatal)
        self.assertIsNone(restarted.choose(1))

    def test_generic_solver_error_leaves_backfill_unresolved_after_restart(self):
        watch = Watch(self.store)
        sources = [SOURCE.replace("&page=1", f"&category2_uid={key}&page=1") for key in (1, 2)]
        for source in sources:
            watch.backfill(source)
        role, task = watch.choose(2)
        old_checkpoint = deepcopy(watch.state)
        failed = Acquisition()
        failed.error = HTTPFailure("Solver failed: SolverError", blocked=True, permanent=True)
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        self.assertEqual("unresolved", watch.state["partitions"][sources[0]]["status"])
        restarted = Watch(self.store, old_checkpoint)
        self.assertFalse(restarted.fatal)
        self.assertEqual("unresolved", restarted.state["partitions"][sources[0]]["status"])
        self.assertFalse(restarted.result()["full_catalogue_complete"])
        self.assertEqual(sources[1], restarted.choose(2)[1]["url"])

    def test_generic_solver_error_does_not_reopen_same_catchup_after_restart(self):
        watch = Watch(self.store)
        watch.state["last_head_ids"] = ["~01"]
        followups = [Request(SOURCE.replace("page=1", "page=2"))]
        watch.start_catchup("first-head", ["~02"], followups)
        role, task = watch.choose(1)
        old_checkpoint = deepcopy(watch.state)
        failed = Acquisition()
        failed.error = HTTPFailure("Solver failed: SolverError", blocked=True, permanent=True)
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        self.assertIsNone(watch.state["sweep"])
        restarted = Watch(self.store, old_checkpoint)
        restarted.start_catchup("first-head", ["~02"], followups)
        self.assertFalse(restarted.fatal)
        self.assertIsNone(restarted.state["sweep"])
        restarted.start_catchup("later-head", ["~03"], followups)
        self.assertNotEqual(task["run_id"], restarted.state["sweep"]["run"])

    def test_retryable_429_is_deferred_without_turning_into_unknown_failure(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HTTPFailure("HTTP 429", status_code=429)
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        self.assertIsNone(watch.choose(1))
        self.assertFalse(Watch(self.store).fatal)

    def test_temporary_hub_capacity_rejection_does_not_pause_healthy_head_lane(self):
        from fl_curiosity.transport import HubLeaseUnavailable

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HubLeaseUnavailable()
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        deferred = self.store.db.execute(
            "SELECT status,attempts FROM tasks WHERE id=?", (task["id"],)
        ).fetchone()
        self.assertEqual(tuple(deferred), ("pending", 0))
        self.assertIsNotNone(watch.choose(0))

    def test_waiting_for_existing_ip_cooldown_never_extends_it(self):
        clock = [1000]
        gate = RateGate(threading.Event(), clock=lambda: clock[0])
        gate.state["ips"]["192.0.2.1"] = {"due": 2800, "failures": 3}
        before = json.loads(json.dumps(gate.state))
        clock[0] = 1100
        gate.outcome("192.0.2.1", HTTPFailure("Upwork route cooling down"))
        self.assertEqual(gate.state, before)

    def test_local_cooldown_keeps_fresh_detail_priority_after_restart_without_resetting_attempts(
        self,
    ):
        from fl_curiosity.upwork import parser

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        self.head(watch, ["~02"], next_page=False)
        role, fresh = watch.choose(2)
        self.assertTrue(fresh["url"].endswith("~02"))
        failed = Acquisition()
        failed.error = HTTPFailure("Upwork route cooling down")
        watch.accept(role, fresh, failed)
        self.assertEqual(
            ("pending", 1),
            tuple(
                self.store.db.execute(
                    "SELECT status,attempts FROM tasks WHERE id=?", (fresh["id"],)
                ).fetchone()
            ),
        )
        self.assertIsNone(
            self.store.db.execute(
                "SELECT 1 FROM responses WHERE task_id=?", (fresh["id"],)
            ).fetchone()
        )
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET ready_at=0 WHERE id=?", (fresh["id"],))
        resumed = Watch(self.store, deepcopy(watch.state), minimum_poll=0, maximum_poll=0)
        role, retry = resumed.choose(2)
        self.assertEqual(fresh["id"], retry["id"])
        self.assertEqual(2, retry["attempts"])
        body = (
            '<script type="application/ld+json">'
            + json.dumps(
                {
                    "@type": "JobPosting",
                    "url": retry["url"],
                    "title": "Fresh detail",
                    "description": "Full description",
                }
            )
            + "</script>"
        ).encode()
        acquired = Acquisition()
        acquired.body, acquired.status = body, 200
        acquired.page = parser.parse(body, retry["url"], "detail")
        resumed.accept(role, retry, acquired)
        saved = self.store.db.execute(
            "SELECT data_json FROM records WHERE record_id='~02'"
        ).fetchone()[0]
        self.assertEqual("detail", json.loads(saved)["capture_kind"])
        self.assertEqual(
            ("pending", 0),
            tuple(
                self.store.db.execute(
                    "SELECT status,attempts FROM tasks WHERE url=? AND kind='detail'",
                    ("https://www.upwork.com/jobs/~01",),
                ).fetchone()
            ),
        )
        self.assertEqual(
            body,
            self.store.db.execute(
                "SELECT body FROM responses WHERE task_id=?", (fresh["id"],)
            ).fetchone()[0],
        )

    def test_unattempted_newer_detail_wins_and_target_failure_keeps_retry_priority(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        self.head(watch, ["~02"], next_page=False)
        role, fresh = watch.choose(2)
        failed = Acquisition()
        failed.error = HTTPFailure("Upwork route cooling down")
        watch.accept(role, fresh, failed)
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET ready_at=0 WHERE id=?", (fresh["id"],))
        self.head(watch, ["~03"], next_page=False)
        role, newer = watch.choose(2)
        self.assertTrue(newer["url"].endswith("~03"))
        failed.error = HTTPFailure("Upwork target network failure")
        watch.accept(role, newer, failed)
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET ready_at=0 WHERE id=?", (newer["id"],))
        role, retry = watch.choose(2)
        self.assertEqual(fresh["id"], retry["id"])
        self.assertEqual(2, retry["attempts"])

    def test_monitor_holding_result_json_does_not_stop_the_watch(self):
        from unittest.mock import patch
        from fl_curiosity.upwork import watch as watch_module

        actual = watch_module.write_json
        refused = []

        def publish(path, value):
            if Path(path).name == "result.json" and not refused:
                refused.append(path)
                error = PermissionError("held by a reader")
                error.winerror = 5
                raise error
            actual(path, value)

        def fake_run(store, factory, *, checkpoint, **options):
            checkpoint({"head_cycles": 1}, {"fatal": False})
            checkpoint({"head_cycles": 2}, {"fatal": False})
            return {"fatal": False}

        with tempfile.TemporaryDirectory(dir=STATE_TESTS) as tmp:
            state = Path(tmp) / "state"
            arguments = ["--db", str(Path(tmp) / "queue.sqlite"), "--state", str(state)]
            arguments += ["--results", str(Path(tmp) / "v2.sqlite")]
            with (
                patch.object(watch_module, "write_json", side_effect=publish),
                patch.object(watch_module, "run_watch", side_effect=fake_run),
            ):
                self.assertEqual(0, watch_module.main(arguments))
            self.assertEqual(1, len(refused))
            self.assertEqual({"fatal": False}, json.loads((state / "result.json").read_text()))
            schedule = json.loads((state / "schedule.json").read_text())
            self.assertEqual(2, schedule["head_cycles"])

    def test_settled_private_details_stay_out_of_the_scheduling_pass(self):
        from fl_curiosity.upwork import parser, watch as watch_module

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        ids = ["~%02d" % number for number in range(1, 6)]
        self.head(watch, ids, next_page=False)
        with self.store.db:
            self.store.db.execute(
                "UPDATE tasks SET status='blocked',error=?,attempts=1 WHERE kind='detail' "
                "AND url NOT LIKE '%~05%'",
                (parser.JOB_PRIVATE,),
            )
        original = watch_module.ROOTS_PER_PASS
        watch_module.ROOTS_PER_PASS = 1
        try:
            role, task = watch.choose(2)
        finally:
            watch_module.ROOTS_PER_PASS = original
        self.assertEqual("detail", role)
        self.assertTrue(task["url"].endswith("~05"))
        plan = " ".join(
            row[3]
            for row in self.store.db.execute(
                "EXPLAIN QUERY PLAN SELECT id FROM tasks "
                "WHERE kind='detail' AND status='pending' AND ready_at<=1"
            )
        )
        self.assertIn("task_ready", plan)

    def test_long_ip_cooldown_refuses_admission_without_waiting_or_changing_history(self):
        from unittest.mock import patch

        clock = [1000.0]
        stop = threading.Event()
        gate = RateGate(stop, clock=lambda: clock[0])
        gate.state["ips"]["192.0.2.1"] = {"due": 1295.760383605957, "failures": 3}
        before = deepcopy(gate.state)

        def advance(seconds):
            clock[0] += seconds

        with patch.object(stop, "wait", side_effect=advance) as waiting:
            with self.assertRaisesRegex(HTTPFailure, "^Upwork route cooling down$"):
                gate.wait("192.0.2.1", max_wait=300)
            waiting.assert_not_called()
        gate.outcome("192.0.2.1", HTTPFailure("Upwork route cooling down"))
        self.assertEqual(before, gate.state)
        self.assertEqual(1000.0, clock[0])

    def test_cooldown_admission_preserves_normal_pacing_and_shorter_lease_budget(self):
        from unittest.mock import patch

        cases = (
            (15, 1, 10, 0, 300, 10, False),
            (15, 1, 15, 1, 300, 15, False),
            (0, 1, 0, 1, 300, 1, False),
            (15, 1, 10, 0, 5, 0, True),
        )
        for per_ip, global_pause, ip_delay, global_delay, budget, elapsed, refused in cases:
            with self.subTest(per_ip=per_ip, ip_delay=ip_delay, budget=budget):
                clock = [1000.0]
                stop = threading.Event()
                gate = RateGate(
                    stop, per_ip=per_ip, global_pause=global_pause, clock=lambda: clock[0]
                )
                gate.state["ips"]["192.0.2.1"] = {"due": 1000 + ip_delay, "failures": 3}
                gate.state["global_due"] = 1000 + global_delay

                def advance(seconds):
                    clock[0] += seconds

                with patch.object(stop, "wait", side_effect=advance):
                    if refused:
                        with self.assertRaisesRegex(HTTPFailure, "^Upwork route cooling down$"):
                            gate.wait("192.0.2.1", max_wait=budget)
                    else:
                        gate.wait("192.0.2.1", max_wait=budget)
                self.assertAlmostEqual(elapsed, clock[0] - 1000)
                self.assertEqual(3, gate.state["ips"]["192.0.2.1"]["failures"])

    def test_confirmed_cloudflare_route_block_is_deferred_and_survives_resume(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HTTPFailure(
            "Upwork Cloudflare route blocked", status_code=403, blocked=True, permanent=True
        )
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        self.assertIsNone(watch.choose(1))
        self.assertFalse(Watch(self.store).fatal)

        with self.store.db:
            self.store.db.execute("UPDATE tasks SET status='blocked' WHERE id=?", (task["id"],))
        self.assertFalse(Watch(self.store).fatal)

    def test_known_terminal_solver_proxy_failure_defers_only_its_task(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HTTPFailure(
            "Solver failed: SolverError: ERROR_PROXY_CONNECTION_FAILED",
            status_code=403,
            blocked=True,
            permanent=True,
        )
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        self.assertFalse(Watch(self.store).fatal)
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET status='blocked' WHERE id=?", (task["id"],))
        self.assertFalse(Watch(self.store).fatal)

    def test_unclassified_403_remains_a_failed_task_without_stopping_other_work(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HTTPFailure("HTTP 403", status_code=403, blocked=True, permanent=True)
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        self.assertFalse(Watch(self.store).fatal)
        self.assertIsNone(watch.candidate(task["run_id"], "never-retry", "detail"))

    def test_private_listing_is_unavailable_without_stopping_other_details(self):
        from fl_curiosity.upwork.details import detail_summary

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01", "~02"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HTTPFailure(
            "upwork_job_private_listing", status_code=403, blocked=True, permanent=True
        )
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        self.assertFalse(Watch(self.store).fatal)
        self.assertEqual(detail_summary(self.store)["unavailable_jobs"], 1)
        self.assertNotEqual(watch.choose(1)[1]["id"], task["id"])

    def test_native_private_listing_is_not_a_route_or_account_failure(self):
        from unittest.mock import patch
        from fl_curiosity.model import ParseError
        from fl_curiosity.transport import HubTransport
        from fl_curiosity.upwork.polite import PoliteTransport
        from fl_curiosity.upwork import parser

        url = "https://www.upwork.com/jobs/~01"
        body = (
            b'<title>Upwork</title><div class="unavailable-reason">'
            b'<div class="reason-text"><h4>This job is a private listing.</h4></div></div>'
        )
        gate = RateGate(threading.Event(), clock=lambda: 1000)
        transport = PoliteTransport(("www.upwork.com",), gate=gate, hub=object())
        transport.route = dict(session_report=dict(exit_ip="192.0.2.1"))
        original = HTTPFailure("HTTP 403", body=body, status_code=403, blocked=True, permanent=True)
        with patch.object(HubTransport, "get", side_effect=original):
            with self.assertRaisesRegex(HTTPFailure, "^upwork_job_private_listing$"):
                transport.get(url)
        self.assertEqual(gate.state["ips"]["192.0.2.1"]["failures"], 0)
        with self.assertRaisesRegex(ParseError, "^upwork_job_private_listing$"):
            parser.parse(body, url, "detail")
        self.assertFalse(parser.private_listing(body, SOURCE))
        self.assertFalse(parser.private_listing(b"<h4>This job is a private listing.</h4>", url))

    def test_only_confirmed_cloudflare_403_is_a_route_block_with_long_cooldown(self):
        from unittest.mock import patch
        from fl_curiosity.transport import HubTransport
        from fl_curiosity.upwork.polite import PoliteTransport

        # Minimal public structure from the actual retained response for task294.
        blocked = (
            b"<title>Attention Required! | Cloudflare</title>"
            b'<div id="cf-error-details"><h1>Sorry, you have been blocked</h1></div>'
        )
        for status, body, expected in (
            (403, blocked, "Upwork Cloudflare route blocked"),
            (401, blocked, "HTTP 401"),
            (403, b"<title>Account access denied</title>", "HTTP 403"),
            (403, b"<h1>Sorry, you have been blocked</h1>", "HTTP 403"),
        ):
            with self.subTest(status=status, body=body):
                gate = RateGate(threading.Event(), clock=lambda: 1000)
                transport = PoliteTransport(("www.upwork.com",), gate=gate, hub=object())
                route = dict(session_report=dict(exit_ip="192.0.2.1"))
                transport.route = route
                original = HTTPFailure(
                    "HTTP " + str(status),
                    body=body,
                    status_code=status,
                    blocked=True,
                    permanent=True,
                )
                with patch.object(HubTransport, "get", side_effect=original):
                    with self.assertRaises(HTTPFailure) as caught:
                        transport.get(SOURCE)
                self.assertEqual(str(caught.exception), expected)
                self.assertEqual(caught.exception.body, body)
                self.assertIs(transport.route, route)
                if expected == "Upwork Cloudflare route blocked":
                    self.assertGreaterEqual(gate.state["ips"]["192.0.2.1"]["due"], 2800)
                else:
                    self.assertIs(caught.exception, original)

    def test_unknown_solver_error_is_never_reclassified_from_its_attached_403_body(self):
        from unittest.mock import patch
        from fl_curiosity.transport import HubTransport
        from fl_curiosity.upwork.polite import PoliteTransport

        for body in (
            b'<title>Attention Required! | Cloudflare</title><div id="cf-error-details">'
            b"You have been blocked</div>",
            b'<div class="unavailable-reason"><div class="reason-text">'
            b"<h4>This job is a private listing.</h4></div></div>",
        ):
            with self.subTest(body=body):
                gate = RateGate(threading.Event())
                transport = PoliteTransport(("www.upwork.com",), gate=gate, hub=object())
                original = HTTPFailure(
                    "Solver failed: SolverUnsettled",
                    body=body,
                    status_code=403,
                    blocked=True,
                    permanent=True,
                )
                with patch.object(HubTransport, "get", side_effect=original):
                    with self.assertRaises(HTTPFailure) as caught:
                        transport.get("https://www.upwork.com/jobs/~01")
                self.assertIs(caught.exception, original)

    def test_crashed_claim_resumes_after_lease_and_saved_head_unknown_stays_isolated(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        role, task = watch.choose(0)
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET lease_until=0 WHERE id=?", (task["id"],))
        resumed = Watch(self.store, watch.state, minimum_poll=0, maximum_poll=0)
        self.assertEqual(task["id"], resumed.choose(0)[1]["id"])
        owned = dict(
            self.store.db.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
        )
        self.store.fail(owned, "Solver failed: SolverUnsettled", blocked=True, permanent=True)
        restarted = Watch(self.store, resumed.state)
        self.assertFalse(restarted.fatal)
        self.assertIsNone(restarted.state["head_run"])
        self.assertIsNone(restarted.candidate(owned["run_id"], "never-retry"))

    def test_commit_before_checkpoint_crash_recovers_head_and_orphan_partition(self):
        from copy import deepcopy
        from fl_curiosity.upwork import parser

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        role, task = watch.choose(0)
        checkpoint = deepcopy(watch.state)
        body = b'<main><article><a href="/jobs/~01">Job</a></article></main>'
        acquired = Acquisition()
        acquired.body = body
        acquired.status = 200
        acquired.page = parser.parse(body, SOURCE, "listing")
        watch.accept(role, task, acquired)
        orphan = watch.create(SOURCE.replace("page=1", "page=2"), "global_backfill")
        recovered = Watch(self.store, checkpoint, minimum_poll=0, maximum_poll=0)
        self.assertIsNone(recovered.state["head_run"])
        self.assertEqual(["~01"], recovered.state["last_head_ids"])
        self.assertEqual(
            orphan, recovered.state["partitions"][SOURCE.replace("page=1", "page=2")]["run"]
        )
        self.assertNotEqual(task["run_id"], recovered.choose(0)[1]["run_id"])
        self.assertEqual("detail", recovered.choose(1)[0])

    def test_completed_head_restart_restores_one_catchup_run_from_persisted_state(self):
        from fl_curiosity.upwork import parser

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        _, task = watch.choose(0)
        checkpoint = deepcopy(watch.state)
        state_path = Path(self.tmp.name) / "schedule.json"
        state_path.write_text(json.dumps(checkpoint), encoding="utf-8")
        body = (
            '<main><article><a href="/jobs/~02">Job</a></article></main>'
            '<a data-test="next-page" href="'
            + html.escape(SOURCE.replace("page=1", "page=2"))
            + '"></a>'
        ).encode()
        acquired = Acquisition()
        acquired.body, acquired.status = body, 200
        acquired.page = parser.parse(body, SOURCE, "listing")
        self.assertTrue(
            save_task(self.store, parser, task, acquired, followup_policy=lambda page, current: [])
        )
        original_response = tuple(
            self.store.db.execute(
                "SELECT * FROM responses WHERE task_id=?", (task["id"],)
            ).fetchone()
        )
        database = self.store.path
        self.store.close()
        # Exit after SQL recovery without updating the old JSON checkpoint.
        # The next process must recover that same catchup, even after completion.
        script = """
import json, runpy, sys
runpy.run_path(sys.argv[1], run_name="_offline_bootstrap")
from fl_curiosity.store import Store
from fl_curiosity.upwork.watch import Watch
store = Store(sys.argv[2])
try:
    with open(sys.argv[3], encoding="utf-8") as handle:
        state = json.load(handle)
    watch = Watch(store, state, minimum_poll=0, maximum_poll=0)
    print(json.dumps(watch.state["sweep"]))
finally:
    store.close()
"""
        result = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                "-B",
                "-c",
                script,
                str(REPO_ROOT / "run.py"),
                str(database),
                str(state_path),
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        recovered_sweep = json.loads(result.stdout)
        self.assertIsNotNone(recovered_sweep)
        self.store = Store(database)
        self.addCleanup(self.store.close)
        resumed = Watch(self.store, json.loads(state_path.read_text(encoding="utf-8")))
        self.assertEqual(recovered_sweep, resumed.state["sweep"])
        self.assertEqual(["~01"], resumed.state["sweep"]["boundary"])
        self.assertEqual(["~02"], resumed.state["last_head_ids"])
        scope = "global_catchup:" + task["run_id"]
        self.assertEqual(
            1,
            self.store.db.execute("SELECT count(*) FROM runs WHERE scope=?", (scope,)).fetchone()[
                0
            ],
        )
        role, catchup = resumed.choose(1)
        self.assertEqual("catchup", role)
        self.assertEqual(SOURCE.replace("page=1", "page=2"), catchup["url"])
        overlap = Acquisition()
        overlap.body, overlap.status = b"overlap", 200
        overlap.page = Page([Record("~01", "job", "Job", parser.BASE + "/jobs/~01")], [])
        resumed.accept(role, catchup, overlap)
        self.assertIsNone(resumed.state["sweep"])
        self.assertEqual("complete", self.store.summary(catchup["run_id"])["status"])
        repeated = Watch(self.store, json.loads(state_path.read_text(encoding="utf-8")))
        self.assertIsNone(repeated.state["sweep"])
        self.assertEqual(
            "complete",
            self.store.db.execute(
                "SELECT status FROM runs WHERE id=?", (catchup["run_id"],)
            ).fetchone()[0],
        )
        self.assertEqual(
            1,
            self.store.db.execute("SELECT count(*) FROM runs WHERE scope=?", (scope,)).fetchone()[
                0
            ],
        )
        self.assertEqual(
            1,
            self.store.db.execute(
                "SELECT count(*) FROM tasks WHERE run_id=?", (catchup["run_id"],)
            ).fetchone()[0],
        )
        self.assertEqual(
            original_response,
            tuple(
                self.store.db.execute(
                    "SELECT * FROM responses WHERE task_id=?", (task["id"],)
                ).fetchone()
            ),
        )
        self.assertEqual(checkpoint, json.loads(state_path.read_text(encoding="utf-8")))
        with self.store.db:
            self.store.db.execute(
                "UPDATE tasks SET status='blocked',error=? WHERE id=?",
                ("Solver failed: SolverUnsettled", catchup["id"]),
            )
        original_task = dict(
            self.store.db.execute("SELECT * FROM tasks WHERE id=?", (catchup["id"],)).fetchone()
        )
        blocked = Watch(self.store, json.loads(state_path.read_text(encoding="utf-8")))
        self.assertFalse(blocked.fatal)
        self.assertIsNone(blocked.state["sweep"])
        self.assertEqual(
            original_task,
            dict(
                self.store.db.execute("SELECT * FROM tasks WHERE id=?", (catchup["id"],)).fetchone()
            ),
        )

    def test_same_ip_shares_rate_across_workers_and_restart_respects_retry_after(self):
        now = [1000.0]
        path = Path(self.tmp.name) / "rates.json"
        gate = RateGate(threading.Event(), path=path, clock=lambda: now[0])
        route = dict(session_report=dict(exit_ip="192.0.2.1"))
        key = gate.key(route)
        self.assertEqual(0, gate.reserve(key))
        self.assertEqual(15, gate.reserve(key))
        self.assertEqual(1, gate.reserve("192.0.2.2"))
        gate.outcome(key, HTTPFailure("HTTP 429"), {"Retry-After": "600"})
        restored = RateGate(threading.Event(), path=path, clock=lambda: now[0])
        self.assertEqual(600, restored.reserve(key))
        now[0] += 600
        self.assertEqual(0, restored.reserve(key))
        self.assertEqual("unverified", gate.key({}))
        self.assertEqual("unverified", gate.key(dict(session_report=dict(exit_ip="unknown"))))
        gate.outcome(key, HTTPFailure("HTTP 429"), {"Retry-After": "NaN"})
        import math

        self.assertTrue(math.isfinite(gate.state["ips"][key]["due"]))

    def test_long_active_detail_keeps_claim_while_stop_drains_and_checkpoints(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        started, release, finished = (threading.Event() for _ in range(3))
        wall = [time.time()]
        initial_time = wall[0]
        controller = threading.get_ident()
        renewals, closed = [], []
        renew = self.store.renew

        class Stop(threading.Event):
            def is_set(self):
                if threading.get_ident() == controller and started.is_set():
                    wall[0] += 100
                    self.set()
                    if wall[0] - initial_time >= 1100:
                        release.set()
                return super().is_set()

        stop = Stop()

        class Transport:
            def get(self, url):
                if "/jobs/~" in url:
                    started.set()
                    if not release.wait(5):
                        raise RuntimeError("Detail result was not released")
                    finished.set()
                    body = (
                        '<script type="application/ld+json">'
                        + json.dumps(
                            {"@type": "JobPosting", "title": "Job", "description": "Description"}
                        )
                        + "</script>"
                    )
                    return body.encode(), 200, url
                if not started.wait(5):
                    raise RuntimeError("Detail worker did not start")
                return b'<main><article><a href="/jobs/~02">Job</a></article></main>', 200, url

            def close(self):
                closed.append(True)

        def checkpoint(state, result):
            if started.is_set() and not finished.is_set():
                wall[0] += 200

        def recorded_renew(task, **options):
            self.assertEqual(controller, threading.get_ident())
            renew(task, **options)
            renewals.append(task["lease_until"])

        clock = SimpleNamespace(time=lambda: wall[0], monotonic=time.monotonic)
        try:
            with (
                patch("fl_curiosity.store.time", SimpleNamespace(time=lambda: wall[0])),
                patch("fl_curiosity.upwork.watch.time", clock),
                patch.object(self.store, "renew", side_effect=recorded_renew),
            ):
                result = run_watch(
                    self.store,
                    Transport,
                    state=watch.state,
                    workers=2,
                    minimum_poll=0,
                    maximum_poll=0,
                    max_requests=2,
                    stop=stop,
                    checkpoint=checkpoint,
                )
        finally:
            release.set()
        self.assertGreaterEqual(wall[0] - initial_time, 1100)
        self.assertGreaterEqual(len(renewals), 2)
        self.assertFalse(result["fatal"])
        self.assertEqual(2, len(closed))
        detail = self.store.db.execute(
            "SELECT t.* FROM tasks t JOIN runs r ON r.id=t.run_id "
            "WHERE r.scope='detail' AND t.url=?",
            ("https://www.upwork.com/jobs/~01",),
        ).fetchone()
        self.assertEqual("done", detail["status"])
        self.assertEqual(1, detail["attempts"])
        self.assertIsNone(detail["owner"])
        self.assertIsNone(detail["lease_until"])

    def test_expired_claim_after_checkpoint_is_not_resurrected_or_dispatched(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from fl_curiosity.store import LostClaim

        wall = [time.time()]
        calls = []

        def checkpoint(state, result):
            if self.store.db.execute("SELECT 1 FROM tasks WHERE status='running'").fetchone():
                wall[0] += 1000

        clock = SimpleNamespace(time=lambda: wall[0], monotonic=time.monotonic)
        with (
            patch("fl_curiosity.store.time", SimpleNamespace(time=lambda: wall[0])),
            patch("fl_curiosity.upwork.watch.time", clock),
            self.assertRaises(LostClaim),
        ):
            run_watch(
                self.store,
                lambda: calls.append(True),
                workers=2,
                max_requests=1,
                checkpoint=checkpoint,
            )
        self.assertEqual([], calls)
        task = self.store.db.execute("SELECT * FROM tasks").fetchone()
        self.assertEqual("pending", task["status"])
        self.assertEqual(1, task["attempts"])
        self.assertIsNone(task["lease_until"])

    def test_global_live_loop_saves_without_waiting_for_a_whole_batch(self):
        entered = threading.Event()
        released = threading.Event()
        lock = threading.Lock()
        heads = [0]

        class Transport:
            solves = 0

            def get(self, url):
                if "/jobs/~" in url:
                    entered.set()
                    if not released.wait(3):
                        raise RuntimeError("Head lane stalled")
                    body = (
                        '<script type="application/ld+json">'
                        + json.dumps(
                            {"@type": "JobPosting", "title": "Job", "description": "Description"}
                        )
                        + "</script>"
                    )
                else:
                    with lock:
                        heads[0] += 1
                        number = heads[0]
                    if number == 2:
                        if not entered.wait(3):
                            raise RuntimeError("Detail lane stalled")
                        released.set()
                    body = '<main><article><a href="/jobs/~01">Job</a></article></main>'
                return body.encode(), 200, url

            def close(self):
                pass

        result = run_watch(
            self.store, Transport, workers=3, minimum_poll=0, maximum_poll=0, max_requests=3
        )
        self.assertFalse(result["fatal"])
        self.assertEqual(1, result["detailed_jobs"])
        self.assertGreaterEqual(heads[0], 2)

    def test_release_failure_still_drains_and_saves_other_active_result(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        entered = threading.Event()
        released = threading.Event()

        class Transport:
            solves = 0

            def get(self, url):
                if url == SOURCE:
                    if not entered.wait(3):
                        raise RuntimeError("No detail overlap")
                    released.set()
                    raise HTTPFailure("Browser challenge", blocked=True, permanent=True)
                entered.set()
                if not released.wait(3):
                    raise RuntimeError("Head did not finish")
                body = (
                    '<script type="application/ld+json">'
                    + json.dumps(
                        {"@type": "JobPosting", "title": "Job", "description": "Description"}
                    )
                    + "</script>"
                )
                return body.encode(), 200, url

            def close(self):
                raise RuntimeError("controlled release failure")

        with self.assertRaisesRegex(RuntimeError, "controlled release failure"):
            run_watch(self.store, Transport, workers=2, max_requests=3)
        data = json.loads(self.store.db.execute("SELECT data_json FROM records").fetchone()[0])
        self.assertEqual("detail", data["capture_kind"])
        self.assertEqual(
            0,
            self.store.db.execute("SELECT count(*) FROM tasks WHERE status='running'").fetchone()[
                0
            ],
        )

    def test_redirect_and_solver_target_retry_each_pass_the_ip_gate(self):
        import time
        from unittest.mock import patch
        from fl_curiosity.upwork.polite import PoliteTransport

        class Gate:
            def __init__(self):
                self.calls = 0
                self.results = 0

            def key(self, route):
                return "192.0.2.1"

            def wait(self, *args, **kwargs):
                self.calls += 1

            def outcome(self, *args, **kwargs):
                self.results += 1

        class Response:
            def __init__(self, status, headers, body):
                self.status_code = status
                self.headers = headers
                self.body = body

            def iter_content(self, chunk_size):
                yield self.body

            def close(self):
                pass

        for first in (
            Response(302, {"Location": SOURCE}, b""),
            Response(403, {}, b"<title>Just a moment...</title>"),
        ):
            gate = Gate()
            responses = iter([first, Response(200, {}, b"body")])

            class Session:
                def __init__(self):
                    self.headers = {}
                    self.cookies = SimpleNamespace(set=lambda *a, **k: None)

                def get(self, *args, **kwargs):
                    return next(responses)

                def close(self):
                    pass

            from types import SimpleNamespace
            from unittest.mock import Mock

            gateway = Mock()
            gateway.check_session.side_effect = (
                [{"action": "continue", "reason": "clean"}]
                if first.status_code == 302
                else [
                    {"action": "continue", "reason": "solved", "cookies": []},
                    {"action": "continue", "reason": "clean"},
                ]
            )
            transport = PoliteTransport(
                ("www.upwork.com",),
                gate=gate,
                gateway=gateway,
                use_session=True,
                solve_challenges=True,
            )
            route = dict(lease_id="s1", session_report=dict(exit_ip="192.0.2.1"))
            transport.route = route
            transport.gateway_session = {"session_id": "s1"}
            transport.http = Session()
            transport.deadline = time.monotonic() + 900
            with patch.object(transport, "_open"):
                self.assertEqual(b"body", transport.get(SOURCE)[0])
            self.assertIs(route, transport.route)
            self.assertEqual(2, gate.calls)
            self.assertEqual(1, gate.results)
