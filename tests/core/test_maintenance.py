"""Queue maintenance never owns a claim while waiting or replays a paid action."""

from contextlib import closing
from copy import deepcopy
from http.client import IncompleteRead
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError

from fl_curiosity.gateway import RouteMaintenanceTimeout as VPNHubMaintenanceTimeout

from fl_curiosity import runner
from fl_curiosity.model import Page, Record, Request
from fl_curiosity.parallel import execute_queue
from fl_curiosity.store import LostClaim, Store
from fl_curiosity.transport import HubMaintenance, HubTransport
from fl_curiosity.upwork.watch import Watch, SOURCE, run_watch
from fl_curiosity.tests.paths import STATE_TESTS


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        root = STATE_TESTS
        root.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(temporary.cleanup)
        self.database = Path(temporary.name) / "queue.sqlite"
        self.store = Store(self.database)
        self.addCleanup(self.store.close)
        self.adapter = SimpleNamespace(
            NAME="upwork",
            DOMAINS=("www.upwork.com",),
            start_url=lambda query: SOURCE,
            parse=lambda body, url, kind: Page(
                [Record("~01", "job", "Job", "https://www.upwork.com/jobs/~01")], []
            ),
        )

    def hub(self, first_error=None):
        hub = Mock()
        hub.acquire.side_effect = [
            first_error or VPNHubMaintenanceTimeout("hub_maintenance"),
            {"lease_id": "new", "local_proxy_url": "http://127.0.0.1:1"},
        ]
        return hub

    def response(self):
        response = Mock(status_code=200, url=SOURCE, headers={})
        response.iter_content.return_value = iter([b"job"])
        return response

    def test_long_maintenance_wait_has_no_claim_or_resource_request(self):
        clock = [time.time()]
        hub = self.hub()
        http = Mock()
        http.get.return_value = self.response()
        waits = []

        def waiting(stop_requested=None, seconds=5):
            row = self.store.db.execute("SELECT * FROM tasks").fetchone()
            self.assertEqual(
                ("pending", 0, None, None),
                tuple(row[k] for k in ("status", "attempts", "owner", "lease_until")),
            )
            http.get.assert_not_called()
            waits.append(clock[0])
            clock[0] += 181  # Longer than the ordinary 120-second claim.
            return True

        with (
            patch("fl_curiosity.store.time.time", side_effect=lambda: clock[0]),
            patch("fl_curiosity.runner.wait_for_maintenance", side_effect=waiting, create=True),
            patch("fl_curiosity.transport.requests.Session", return_value=http),
            HubTransport(self.adapter.DOMAINS, hub=hub) as transport,
        ):
            result = runner.collect(self.store, self.adapter, transport, max_requests=1, pause=0)
        self.assertEqual("complete", result["status"])
        self.assertEqual(1, result["requests_this_invocation"])
        self.assertEqual(1, len(waits))
        self.assertEqual(1, http.get.call_count)
        self.assertEqual(
            [0, 0], [call.kwargs["maintenance_wait_seconds"] for call in hub.acquire.call_args_list]
        )
        row = self.store.db.execute("SELECT * FROM tasks").fetchone()
        self.assertEqual(("done", 1), (row["status"], row["attempts"]))
        hub.release.assert_called_once_with("new")

    def test_stop_during_maintenance_leaves_durable_pending_without_attempt(self):
        stop = threading.Event()
        hub = self.hub()

        def waiting(*args, **kwargs):
            stop.set()
            return False

        with (
            patch("fl_curiosity.runner.wait_for_maintenance", side_effect=waiting, create=True),
            HubTransport(self.adapter.DOMAINS, hub=hub) as transport,
        ):
            result = runner.collect(
                self.store,
                self.adapter,
                transport,
                max_requests=1,
                pause=0,
                stop_requested=stop.is_set,
            )
        self.assertEqual(0, result["requests_this_invocation"])
        with closing(Store(self.database)) as reopened:
            row = reopened.db.execute("SELECT * FROM tasks").fetchone()
            self.assertEqual(
                ("pending", 0, None, None),
                tuple(row[k] for k in ("status", "attempts", "owner", "lease_until")),
            )
            self.assertEqual(0, reopened.db.execute("SELECT count(*) FROM responses").fetchone()[0])

    def test_generic_acquire_timeout_is_not_maintenance_or_replayed(self):
        errors = (
            TimeoutError("ambiguous POST outcome"),
            ConnectionResetError("ambiguous POST outcome"),
            URLError(ConnectionResetError("ambiguous POST outcome")),
            IncompleteRead(b"partial acquisition response"),
            json.JSONDecodeError("broken acquisition response", "{", 1),
        )
        for error in errors:
            with self.subTest(error=type(error).__name__):
                hub = self.hub(error)
                hub.acquire.side_effect = error
                with HubTransport(self.adapter.DOMAINS, hub=hub) as transport:
                    result = runner.collect(
                        self.store, self.adapter, transport, max_requests=3, pause=0, fresh=True
                    )
                self.assertEqual(1, result["requests_this_invocation"])
                self.assertEqual(1, hub.acquire.call_count)
                row = self.store.db.execute(
                    "SELECT * FROM tasks ORDER BY id DESC LIMIT 1"
                ).fetchone()
                self.assertEqual(1, row["attempts"])
                self.assertEqual("blocked", row["status"])
                self.assertEqual("Hub lease acquisition outcome unknown", row["error"])

    def test_hub_request_conflict_or_gone_blocks_before_target(self):
        for status in (409, 410):
            with self.subTest(status=status):
                hub = Mock()
                hub.acquire.side_effect = HTTPError(
                    "http://127.0.0.1:18889/v1/lease-requests", status, "fixture", {}, None
                )
                with (
                    patch("fl_curiosity.transport.requests.Session") as session,
                    HubTransport(self.adapter.DOMAINS, hub=hub) as transport,
                ):
                    acquired = runner.acquire_task(
                        self.adapter, transport, {"url": SOURCE, "kind": "listing", "id": 1}
                    )
                self.assertTrue(acquired.error.blocked)
                self.assertTrue(acquired.error.permanent)
                self.assertEqual(str(acquired.error), "Hub lease acquisition outcome unknown")
                self.assertEqual(hub.acquire.call_count, 1)
                session.assert_not_called()
                hub.release.assert_not_called()

    def test_watch_keeps_head_checkpoint_and_does_not_mark_maintenance_fatal(self):
        clock = [time.time()]
        watch = Watch(self.store, clock=lambda: clock[0])
        role, task = watch.choose(0)
        head = watch.state["head_run"]
        with HubTransport(self.adapter.DOMAINS, hub=self.hub()) as transport:
            acquired = runner.acquire_task(self.adapter, transport, task)
        watch.accept(role, task, acquired)
        self.assertFalse(watch.fatal)
        self.assertEqual(head, watch.state["head_run"])
        self.assertEqual(0, watch.state["head_cycles"])
        self.assertEqual(0, watch.state["details_saved"])
        self.assertIsNone(watch.choose(0))
        row = self.store.db.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
        self.assertEqual(("pending", 0), (row["status"], row["attempts"]))
        clock[0] += 181
        with patch("fl_curiosity.store.time.time", side_effect=lambda: clock[0]):
            resumed = Watch(self.store, deepcopy(watch.state), clock=lambda: clock[0])
            role, retry = resumed.choose(0)
            self.assertEqual(task["id"], retry["id"])
            acquired = runner.Acquisition()
            acquired.body, acquired.status = b"actual completed page", 200
            acquired.page = self.adapter.parse(acquired.body, retry["url"], retry["kind"])
            resumed.accept(role, retry, acquired)
        self.assertFalse(resumed.fatal)
        self.assertEqual(1, resumed.state["head_cycles"])

    def test_acquisition_response_without_lease_identity_is_not_replayed(self):
        for payload in ([], {}, {"lease_id": None}, {"lease_id": ""}):
            with self.subTest(payload=payload):
                hub = Mock()
                hub.acquire.return_value = payload
                with (
                    patch("fl_curiosity.transport.requests.Session") as session,
                    HubTransport(self.adapter.DOMAINS, hub=hub) as transport,
                ):
                    result = runner.collect(
                        self.store, self.adapter, transport, max_requests=3, pause=0, fresh=True
                    )
                self.assertEqual("blocked", result["status"])
                self.assertEqual(1, hub.acquire.call_count)
                session.assert_not_called()
                hub.release.assert_not_called()

    def test_parallel_recovery_uses_new_leases_without_consuming_request_budget(self):
        run = self.store.start("upwork", SOURCE)
        seed = self.store.claim(run, "seed")
        urls = ["https://www.upwork.com/jobs/~01", "https://www.upwork.com/jobs/~02"]
        self.store.finish(seed, Page([], [Request(url, "detail") for url in urls]), b"seed")
        clock = [time.time()]
        maintenance = [True]
        lock = threading.Lock()
        barrier = threading.Barrier(2, timeout=3)
        calls, released, gets, waits = [], [], [], []

        def acquire(**options):
            with lock:
                calls.append(options)
                if maintenance[0]:
                    raise VPNHubMaintenanceTimeout("hub_maintenance")
                return {
                    "lease_id": "new-" + str(len(calls)),
                    "local_proxy_url": "http://127.0.0.1:1",
                }

        def session(**options):
            owner = threading.get_ident()
            http = Mock()

            def get(url, **kwargs):
                self.assertEqual(owner, threading.get_ident())
                self.assertFalse(maintenance[0])
                barrier.wait()
                gets.append(url)
                return self.response()

            http.get.side_effect = get
            http.close.side_effect = lambda: self.assertEqual(owner, threading.get_ident())
            return http

        hub = SimpleNamespace(acquire=acquire, release=lambda lease: released.append(lease))

        def stopped():
            pending = self.store.db.execute(
                "SELECT * FROM tasks WHERE id!=?", (seed["id"],)
            ).fetchall()
            if (
                maintenance[0]
                and len(calls) == 2
                and all(row["status"] == "pending" and row["attempts"] == 0 for row in pending)
            ):
                self.assertTrue(
                    all(row["owner"] is None and row["lease_until"] is None for row in pending)
                )
                self.assertFalse(gets)
                waits.append(True)
                maintenance[0] = False
                clock[0] += 181
            return False

        completed = []
        with (
            patch("fl_curiosity.store.time.time", side_effect=lambda: clock[0]),
            patch("fl_curiosity.transport.requests.Session", side_effect=session),
        ):
            result = execute_queue(
                self.store,
                self.adapter,
                [run],
                workers=2,
                transport_factory=lambda: HubTransport(self.adapter.DOMAINS, hub=hub),
                max_requests=2,
                stop_requested=stopped,
                after_task=lambda *args: completed.append(args),
            )
        self.assertEqual([True], waits)
        self.assertEqual(2, result["requests_this_invocation"])
        self.assertEqual(2, len(completed))
        self.assertCountEqual(urls, gets)
        self.assertEqual(2, len(set(released)))
        self.assertTrue(all(call["maintenance_wait_seconds"] == 0 for call in calls))
        self.assertEqual(
            [1, 1],
            [
                row[0]
                for row in self.store.db.execute(
                    "SELECT attempts FROM tasks WHERE id!=?", (seed["id"],)
                )
            ],
        )

    def test_refund_preserves_prior_failure_and_rejects_stale_handoff(self):
        run = self.store.start("upwork", SOURCE)
        task = self.store.claim(run, "worker")
        self.store.fail(task, "earlier HTTP failure", body=b"previous response", status_code=500)
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET ready_at=0")
        task = self.store.claim(run, "worker")
        self.store.defer_maintenance(task, ready_at=time.time() + 600)
        row = self.store.db.execute("SELECT * FROM tasks").fetchone()
        self.assertEqual(
            ("pending", 1, "earlier HTTP failure"), (row["status"], row["attempts"], row["error"])
        )
        self.assertEqual(
            b"previous response", self.store.db.execute("SELECT body FROM responses").fetchone()[0]
        )
        with self.assertRaises(LostClaim):
            self.store.defer_maintenance(task, ready_at=0)
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET ready_at=0")
        current = self.store.claim(run, "worker")
        with self.assertRaises(LostClaim):
            self.store.defer_maintenance(task, ready_at=0)
        self.assertEqual(2, current["attempts"])

    def test_claims_in_one_clock_tick_stay_distinct(self):
        run = self.store.start("upwork", SOURCE)
        with patch("fl_curiosity.store.time.time", return_value=1_800_000_000.0):
            stale = self.store.claim(run, "worker")
            self.store.defer_maintenance(stale, ready_at=0)
            current = self.store.claim(run, "worker")
            with self.assertRaises(LostClaim):
                self.store.defer_maintenance(stale, ready_at=0)
            self.store.defer_maintenance(current, ready_at=0)

    def test_renewed_claims_in_one_clock_tick_stay_distinct(self):
        for renew_first in (False, True):
            with (
                self.subTest(renew_first=renew_first),
                patch("fl_curiosity.store.time.time", return_value=1_800_000_000.0),
            ):
                run = self.store.start("upwork", SOURCE, fresh=True)
                stale = self.store.claim(run, "worker", seconds=60 if renew_first else 120)
                if renew_first:
                    self.store.renew(stale)
                self.store.defer_maintenance(dict(stale), ready_at=0)
                current = self.store.claim(run, "worker", seconds=120 if renew_first else 60)
                self.store.renew(current)
                with self.assertRaises(LostClaim):
                    self.store.defer_maintenance(stale, ready_at=0)
                self.store.defer_maintenance(current, ready_at=0)

    def test_concurrent_reclaim_cannot_be_refunded_by_old_worker(self):
        run = self.store.start("upwork", SOURCE)
        task = self.store.claim(run, "old", seconds=1)
        clock = [task["lease_until"] - 0.5]
        connection = self.store.db
        replaced = []
        with closing(Store(self.database)) as other:

            class InterleavedConnection:
                def __getattr__(self, name):
                    return getattr(connection, name)

                def __enter__(self):
                    connection.__enter__()
                    return self

                def __exit__(self, *args):
                    return connection.__exit__(*args)

                def execute(self, sql, parameters=()):
                    if sql.startswith("UPDATE tasks SET status='pending'") and not replaced:
                        clock[0] = task["lease_until"] + 1
                        replaced.append(other.claim(run, "new"))
                    return connection.execute(sql, parameters)

            self.store.db = InterleavedConnection()
            try:
                with patch("fl_curiosity.store.time.time", side_effect=lambda: clock[0]):
                    with self.assertRaises(LostClaim):
                        self.store.defer_maintenance(task, ready_at=clock[0] + 5)
                row = other.db.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
                self.assertEqual(
                    ("running", "new", 2), (row["status"], row["owner"], row["attempts"])
                )
                self.assertEqual(replaced[0]["lease_until"], row["lease_until"])
            finally:
                self.store.db = connection

    def test_paid_solver_failure_never_enters_maintenance_handoff(self):
        from fl_curiosity.tests.core.test_managed_transport import HTTP

        gateway = Mock()
        gateway.create_session.return_value = {
            "session_id": "managed-test",
            "site": "upwork",
            "route": "fixture-provider",
            "exit_ip": "8.8.8.8",
            "expires_at": time.time() + 900,
            "proxy_url": "http://managed-test:pw@127.0.0.1:1234",
            "cookies": [],
            "user_agent": "Test",
        }
        gateway.check_session.return_value = {
            "action": "closed",
            "reason": "blocked",
            "error": "permanent_refusal",
            "retryable": False,
        }
        http = HTTP({"local_proxy_url": "http://managed-test:pw@127.0.0.1:1234"})
        with (
            patch("fl_curiosity.transport.requests.Session", return_value=http),
            patch("fl_curiosity.runner.wait_for_maintenance") as waiting,
            HubTransport(
                self.adapter.DOMAINS, gateway=gateway, use_session=True, solve_challenges=True
            ) as transport,
        ):
            result = runner.collect(self.store, self.adapter, transport, max_requests=3, pause=0)
        self.assertEqual("blocked", result["status"])
        self.assertEqual(1, result["requests_this_invocation"])
        self.assertEqual(1, gateway.create_session.call_count)
        self.assertEqual(1, http.calls.count(SOURCE))
        waiting.assert_not_called()

    def test_watch_request_budget_excludes_maintenance_and_checkpoint_survives_stop(self):
        for stop_in_maintenance in (False, True):
            with self.subTest(stop_in_maintenance=stop_in_maintenance):
                with self.store.db:
                    for table in ("observations", "responses", "tasks", "records", "runs"):
                        self.store.db.execute("DELETE FROM " + table)
                stop = threading.Event()
                checkpoints = []
                hub = self.hub()
                http = Mock()
                response = self.response()
                response.iter_content.return_value = iter(
                    [b'<main><article><a href="/jobs/~01">Job</a></article></main>']
                )
                http.get.return_value = response

                def checkpoint(state, result):
                    checkpoints.append(deepcopy(state))
                    if stop_in_maintenance and hub.acquire.call_count == 1:
                        row = self.store.db.execute(
                            "SELECT * FROM tasks WHERE status='pending'"
                        ).fetchone()
                        if row and row["attempts"] == 0:
                            stop.set()

                with (
                    patch.object(HubMaintenance, "retry_after_seconds", 0),
                    patch("fl_curiosity.transport.requests.Session", return_value=http),
                ):
                    result = run_watch(
                        self.store,
                        lambda: HubTransport(self.adapter.DOMAINS, hub=hub),
                        workers=2,
                        max_requests=1,
                        stop=stop,
                        checkpoint=checkpoint,
                    )
                self.assertFalse(result["fatal"])
                if stop_in_maintenance:
                    self.assertEqual(0, http.get.call_count)
                    self.assertIsNotNone(checkpoints[-1]["head_run"])
                    row = self.store.db.execute("SELECT * FROM tasks").fetchone()
                    self.assertEqual(
                        ("pending", 0, None), (row["status"], row["attempts"], row["owner"])
                    )
                else:
                    self.assertEqual(1, http.get.call_count)
                    self.assertEqual(1, checkpoints[-1]["head_cycles"])
                    self.assertIsNone(checkpoints[-1]["head_run"])


if __name__ == "__main__":
    unittest.main()
