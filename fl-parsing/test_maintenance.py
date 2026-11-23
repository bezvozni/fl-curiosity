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
from urllib.error import URLError

from antibot_bypass import VPNHubMaintenanceTimeout

from . import runner
from .model import Page, Record, Request
from .parallel import execute_queue
from .store import LostClaim, Store
from .transport import HubMaintenance, HubTransport
from .upwork.watch import Watch, SOURCE, run_watch


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).parent / "state/tests"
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
            patch("fl_parsing.store.time.time", side_effect=lambda: clock[0]),
            patch("fl_parsing.runner.wait_for_maintenance", side_effect=waiting, create=True),
            patch("fl_parsing.transport.requests.Session", return_value=http),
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
            patch("fl_parsing.runner.wait_for_maintenance", side_effect=waiting, create=True),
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
        with patch("fl_parsing.store.time.time", side_effect=lambda: clock[0]):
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
                    patch("fl_parsing.transport.requests.Session") as session,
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
            patch("fl_parsing.store.time.time", side_effect=lambda: clock[0]),
            patch("fl_parsing.transport.requests.Session", side_effect=session),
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
                with patch("fl_parsing.store.time.time", side_effect=lambda: clock[0]):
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
        hub = Mock()
        hub.acquire.return_value = {
            "lease_id": "paid",
            "local_proxy_url": "http://paid:p@127.0.0.1:1",
            "external_proxy_url": "http://paid:p@127.0.0.1:2",
            "expires_at": time.time() + 900,
            "session_report": {"exit_ip": "192.0.2.1"},
            "allowed_domains": ["www.upwork.com", "api.ipify.org"],
        }
        solver = Mock(
            timeout=30, domains=self.adapter.DOMAINS, proxy_domains=(), terminal_errors=()
        )
        solver.solve.side_effect = VPNHubMaintenanceTimeout("not an acquisition error")
        http = Mock()
        http.trust_env = False
        http.proxies = dict.fromkeys(("http", "https"), hub.acquire.return_value["local_proxy_url"])
        response = self.response()
        response.headers = {"cf-mitigated": "challenge"}
        response.iter_content.return_value = iter([b"<title>Just a moment...</title>"])
        ip = Mock(status_code=200, text="192.0.2.1")
        http.get.side_effect = lambda url, **kwargs: ip if "ipify.org" in url else response
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            patch("fl_parsing.runner.wait_for_maintenance") as waiting,
            HubTransport(self.adapter.DOMAINS, hub=hub, solver=solver) as transport,
        ):
            result = runner.collect(self.store, self.adapter, transport, max_requests=3, pause=0)
        self.assertEqual("blocked", result["status"])
        self.assertEqual(1, result["requests_this_invocation"])
        self.assertEqual(1, hub.acquire.call_count)
        self.assertEqual(1, sum(call.args[0] == SOURCE for call in http.get.call_args_list))
        self.assertEqual(1, solver.solve.call_count)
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
                    patch("fl_parsing.transport.requests.Session", return_value=http),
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
