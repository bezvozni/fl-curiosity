"""Concurrency proofs for the shared HTTP queue and Upwork entry points."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import telemetry
from .model import Page, Record, Request
from .parallel import execute_queue
from .runner import collect
from .store import Store
from .transport import HTTPFailure, HubTransport, SolveBudget
from .upwork import parser
from .upwork.http import collect_run

SOURCE = "https://www.upwork.com/nx/search/jobs/?sort=recency&page=1"


class Network:
    def __init__(self, responses=None, barrier=None, delay=0.01, stop=None):
        self.lock = threading.Lock()
        self.responses = responses or {}
        self.barrier = barrier
        self.delay = delay
        self.stop = stop
        self.calls, self.sessions, self.closed, self.starts = [], [], [], []
        self.active = self.peak = 0

    def factory(self):
        network = self
        identity = threading.get_ident()
        with self.lock:
            network.sessions.append(identity)

        class Transport:
            solves = 0

            def get(self, url):
                assert threading.get_ident() == identity
                with network.lock:
                    network.calls.append(url)
                    network.starts.append(time.perf_counter())
                    network.active += 1
                    network.peak = max(network.peak, network.active)
                try:
                    if network.barrier:
                        network.barrier.wait(timeout=5)
                    if network.stop:
                        network.stop.set()
                    time.sleep(network.delay)
                    value = network.responses.get(url, url.encode())
                    if isinstance(value, Exception):
                        raise value
                    return value, 200, url
                finally:
                    with network.lock:
                        network.active -= 1

            def close(self):
                assert threading.get_ident() == identity
                with network.lock:
                    network.closed.append(identity)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        return Transport()


class ParallelTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).parent / "state/tests"
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "queue.sqlite")
        self.addCleanup(self.store.close)
        self.adapter = SimpleNamespace(
            NAME="upwork",
            DOMAINS=("www.upwork.com",),
            start_url=lambda query: SOURCE,
            parse=lambda body, url, kind: Page(
                [Record(url.rsplit("/", 1)[-1], "job", "Job", url)], []
            ),
        )

    def seed(self, count, source=SOURCE):
        run = self.store.start("upwork", source, scope="full", fresh=True)
        task = self.store.claim(run, "seed")
        urls = [f"https://www.upwork.com/jobs/~0{index:04d}" for index in range(count)]
        self.store.finish(task, Page([], [Request(url, "detail") for url in urls]), b"seed")
        return run, urls

    def test_eight_workers_overlap_and_commit_each_task_once(self):
        run, urls = self.seed(16)
        network = Network(barrier=threading.Barrier(8))
        result = execute_queue(
            self.store,
            self.adapter,
            [run],
            workers=8,
            transport_factory=network.factory,
            max_requests=16,
        )
        self.assertEqual(8, network.peak)
        self.assertEqual(Counter(urls), Counter(network.calls))
        self.assertEqual(16, result["requests_this_invocation"])
        self.assertEqual(8, result["workers_used"])
        self.assertEqual(Counter(network.sessions), Counter(network.closed))
        self.assertEqual(
            16, self.store.db.execute("SELECT count(*) FROM observations").fetchone()[0]
        )
        self.assertEqual("complete", self.store.summary(run)["status"])
        self.assertEqual("ok", self.store.db.execute("PRAGMA integrity_check").fetchone()[0])
        self.assertFalse(self.store.db.execute("PRAGMA foreign_key_check").fetchall())

    def test_request_and_detail_budgets_are_global(self):
        for maximum, details, expected in ((3, None, 3), (10, 2, 2)):
            with self.subTest(maximum=maximum, details=details):
                run, _ = self.seed(12)
                network = Network()
                result = execute_queue(
                    self.store,
                    self.adapter,
                    [run],
                    workers=8,
                    transport_factory=network.factory,
                    max_requests=maximum,
                    stop_after=details,
                )
                self.assertEqual(expected, len(network.calls))
                self.assertEqual(expected, result["details_this_invocation"])
                self.assertEqual(12 - expected, self.store.summary(run)["tasks"]["pending"])

    def test_stop_drains_active_work_and_preserves_unstarted_tasks(self):
        run, urls = self.seed(12)
        stop = threading.Event()
        network = Network(barrier=threading.Barrier(3), stop=stop)
        result = execute_queue(
            self.store,
            self.adapter,
            [run],
            workers=3,
            transport_factory=network.factory,
            max_requests=12,
            stop_requested=stop.is_set,
        )
        self.assertEqual("stop_file", result["stop_reason"])
        self.assertEqual(3, result["requests_this_invocation"])
        self.assertEqual({"done": 4, "pending": 9}, self.store.summary(run)["tasks"])
        self.assertEqual(Counter(network.sessions), Counter(network.closed))
        continued = execute_queue(
            self.store,
            self.adapter,
            [run],
            workers=2,
            transport_factory=Network().factory,
            max_requests=20,
        )
        self.assertEqual(9, continued["requests_this_invocation"])
        self.assertEqual("complete", self.store.summary(run)["status"])

    def test_unknown_solver_outcome_stops_admission_and_saves_active_success(self):
        run, urls = self.seed(8)
        network = Network(
            {urls[0]: HTTPFailure("Solver failed: SolverUnsettled", blocked=True, permanent=True)},
            barrier=threading.Barrier(2),
        )
        result = execute_queue(
            self.store,
            self.adapter,
            [run],
            workers=2,
            transport_factory=network.factory,
            max_requests=8,
        )
        self.assertEqual("task_error", result["stop_reason"])
        self.assertEqual(2, len(network.calls))
        self.assertEqual({"blocked": 1, "done": 2, "pending": 6}, self.store.summary(run)["tasks"])
        self.assertEqual(Counter(network.sessions), Counter(network.closed))

    def test_pacing_applies_across_workers(self):
        run, _ = self.seed(5)
        network = Network(delay=0.11)
        execute_queue(
            self.store,
            self.adapter,
            [run],
            workers=4,
            transport_factory=network.factory,
            max_requests=5,
            pause=0.04,
        )
        starts = sorted(network.starts)
        self.assertTrue(all(b - a >= 0.035 for a, b in zip(starts, starts[1:])), starts)
        self.assertGreater(network.peak, 1)

    def test_global_solver_budget_and_short_lease_preflight(self):
        budget = SolveBudget(3)
        lock = threading.Lock()
        calls = []

        class Solver:
            timeout = 240
            domains = ("www.upwork.com",)
            proxy_domains = ()

            def solve(self, url, proxy):
                with lock:
                    calls.append(proxy)
                return dict(user_agent="Agent", cookies={"cf_clearance": "fixture"}, expires_in=600)

        def solve(index, remaining=900):
            transport = HubTransport(
                ("www.upwork.com",),
                hub=object(),
                solver=Solver(),
                max_solves=100,
                solve_budget=budget,
            )
            identity = "lease-" + str(index)
            transport.route = {
                "lease_id": identity,
                "local_proxy_url": f"http://{identity}:p@127.0.0.1:1234",
                "external_proxy_url": f"http://{identity}:p@proxy-{index}.test:80",
                "expires_at": time.time() + remaining,
                "session_report": {"exit_ip": "203.0.113.1"},
                "allowed_domains": ["www.upwork.com", "api.ipify.org"],
            }
            from .test_managed_transport import HTTP

            transport.http = HTTP(transport.route)
            transport.deadline = time.monotonic() + remaining
            try:
                transport._solve(SOURCE)
            except HTTPFailure:
                pass

        solve(-1, 319)
        self.assertEqual(3, budget.remaining)
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(solve, range(8)))
        self.assertEqual(3, len(calls))
        self.assertEqual(0, budget.remaining)

    def test_pacer_rechecks_a_wait_that_returns_early(self):
        from .parallel import FetchPool

        clock = [0.0]
        waits = []

        class Stop:
            def is_set(self):
                return False

            def wait(self, seconds):
                waits.append(seconds)
                clock[0] += seconds / 2 if len(waits) == 1 else seconds
                return False

        pool = FetchPool(1, lambda: None, 0.1, None, Stop())
        starts = []
        transport = SimpleNamespace(get=lambda url: starts.append(clock[0]))
        with patch("fl_parsing.parallel.time.perf_counter", side_effect=lambda: clock[0]):
            pool.paced_get(transport, SOURCE)
            pool.paced_get(transport, SOURCE)
        self.assertEqual([0, 0.1], starts)
        self.assertEqual([0.1, 0.05], waits)

    def test_upwork_parallel_sources_share_selection_and_resume_pause(self):
        source2 = SOURCE.replace("page=1", "page=2")
        detail = "https://www.upwork.com/jobs/~00001"

        def parse(body, url, kind):
            return Page([], [Request(detail, "detail")]) if kind == "listing" else Page([], [])

        clock = [0.0]
        sleeps = []

        def sleep(seconds):
            sleeps.append(seconds)
            clock[0] += seconds

        network = Network()
        directory = self.root / "multiple"
        with patch("fl_parsing.upwork.http.parser.parse", side_effect=parse):
            discovery = collect_run(
                directory,
                [SOURCE, source2],
                workers=2,
                transport_factory=network.factory,
                max_requests=2,
                pause=10,
                phase="discovery",
                item_limit=1,
                clock=lambda: clock[0],
                sleep=sleep,
            )
            completed = collect_run(
                directory,
                [SOURCE, source2],
                workers=4,
                transport_factory=network.factory,
                max_requests=10,
                pause=10,
                phase="details",
                item_limit=1,
                clock=lambda: clock[0],
                sleep=sleep,
            )
        self.assertEqual([10, 10], sleeps)
        self.assertEqual(1, len(discovery["selected_ids"]))
        self.assertEqual(1, completed["requests_this_invocation"])
        self.assertTrue(completed["complete"])
        self.assertEqual(Counter([SOURCE, source2, detail]), Counter(network.calls))

    def test_worker_telemetry_keeps_page_and_error_contexts_separate(self):
        from .test_telemetry import Publisher

        run, urls = self.seed(2)
        network = Network(
            {urls[0]: HTTPFailure("HTTP 403", blocked=True, permanent=True)},
            barrier=threading.Barrier(2),
        )
        publisher = Publisher()
        with telemetry.observe("upwork", "test", publisher) as observation:
            execute_queue(
                self.store,
                self.adapter,
                [run],
                workers=2,
                transport_factory=network.factory,
                max_requests=2,
            )
            self.assertEqual(1, observation.values["saves"])
            self.assertEqual(1, observation.values["task_errors"])
            error = observation.values["last_errors"][-1]
            saved = observation.values["last_save"]
            self.assertEqual(urls[0], error["page_context"]["public_url"])
            self.assertEqual(urls[1], saved["page_context"]["public_url"])
        workers = {
            values.get("worker")
            for _, _, values in publisher.calls
            if str(values.get("worker", "")).startswith("queue:")
        }
        self.assertEqual({"queue:1", "queue:2"}, workers)

    def test_parallel_contexts_persist_through_real_sdk_and_isolated_intake(self):
        import importlib.util
        from http.server import ThreadingHTTPServer

        def load(name, path):
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module

        track = load("parallel_test_track", telemetry.SDK)
        intake = load("parallel_test_intake", telemetry.SDK.parent.parent / "event_bus/server.py")
        intake.ROOT = self.root
        path = self.root / "events.sqlite"
        database = intake.Store(path)
        server = ThreadingHTTPServer(("127.0.0.1", 0), intake.Handler)
        server.store = database
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        publisher = track.Reporter(
            "upwork", endpoint=f"http://127.0.0.1:{server.server_port}/api/events", heartbeat=60
        )
        run, urls = self.seed(2)
        network = Network(barrier=threading.Barrier(2))
        try:
            with telemetry.observe("upwork", "parallel-isolated", publisher):
                execute_queue(
                    self.store,
                    self.adapter,
                    [run],
                    workers=2,
                    transport_factory=network.factory,
                    max_requests=2,
                )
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
            workers = [
                w
                for w in database.snapshot("upwork")["workers"]
                if w["worker"].startswith("queue:")
            ]
            self.assertEqual(2, len(workers))
            self.assertEqual(
                set(urls), {w["values"]["last_save"]["page_context"]["public_url"] for w in workers}
            )
            self.assertTrue(all(w["values"]["role"] == "queue_worker" for w in workers))
            history = database.history("upwork", limit=1000)
            self.assertTrue(all(len(json.dumps(event).encode()) < 65536 for event in history))
        finally:
            database.close()

    def test_real_upwork_fixtures_parallel_details_resume_and_limits(self):
        from .upwork.test_http import URL, FIXTURE

        source_page = parser.parse(FIXTURE.read_bytes(), URL)
        responses = {URL: FIXTURE.read_bytes()}
        for record, request in zip(source_page.records, source_page.followups):
            native = dict(
                **{"@type": "JobPosting"},
                url=request.url,
                title=record.title,
                description=record.description,
            )
            responses[request.url] = (
                "<main><h1>"
                + record.title
                + '</h1></main><script type="application/ld+json">'
                + json.dumps(native)
                + "</script>"
            ).encode()
        catalogue_path = self.root / "catalogue.sqlite"
        from .upwork.dom_parser import Catalogue

        catalogue = Catalogue(catalogue_path)
        self.addCleanup(catalogue.db.close)
        directory = self.root / "run"
        network = Network(responses)
        discovery = collect_run(
            directory,
            [URL],
            workers=4,
            transport_factory=network.factory,
            pause=0,
            phase="discovery",
            max_requests=1,
            catalogue=catalogue,
        )
        self.assertTrue(discovery["phase_complete"])
        self.assertFalse(discovery["complete"])
        details = Network(responses, barrier=threading.Barrier(2))
        result = collect_run(
            directory,
            [URL],
            workers=2,
            transport_factory=details.factory,
            pause=0,
            phase="details",
            max_requests=2,
            catalogue=catalogue,
        )
        self.assertTrue(result["complete"])
        self.assertEqual(2, details.peak)
        self.assertEqual(2, result["details_this_invocation"])
        self.assertEqual(4, catalogue.db.execute("SELECT count(*) FROM observations").fetchone()[0])
        replay = Network(responses)
        collect_run(
            directory,
            [URL],
            workers=4,
            transport_factory=replay.factory,
            pause=0,
            phase="all",
            max_requests=10,
            catalogue=catalogue,
        )
        self.assertEqual([], replay.calls)
        self.assertEqual(4, catalogue.db.execute("SELECT count(*) FROM observations").fetchone()[0])

        limited = collect_run(
            self.root / "limited",
            [URL],
            workers=8,
            transport_factory=Network(responses).factory,
            pause=0,
            max_requests=10,
            item_limit=1,
            stop_after=1,
        )
        self.assertEqual(1, len(limited["selected_ids"]))
        self.assertEqual(1, limited["details_this_invocation"])
        self.assertEqual(2, limited["requests_this_invocation"])

    def test_dynamic_pagination_is_shared_and_never_requests_same_task_twice(self):
        next_page = SOURCE.replace("page=1", "page=2")
        detail = "https://www.upwork.com/jobs/~00001"

        def parse(body, url, kind):
            return (
                Page([], [Request(next_page), Request(detail, "detail")])
                if url == SOURCE
                else Page([], [])
            )

        adapter = SimpleNamespace(**{**vars(self.adapter), "parse": parse})
        network = Network()
        result = collect(
            self.store,
            adapter,
            None,
            workers=4,
            transport_factory=network.factory,
            max_requests=10,
            pause=0,
        )
        self.assertEqual("complete", result["status"])
        self.assertEqual(Counter([SOURCE, next_page, detail]), Counter(network.calls))

    def test_interleaved_phase_alternates_admission_without_losing_followups(self):
        run, _ = self.seed(3)
        page2 = SOURCE.replace("page=1", "page=2")
        self.store.db.execute(
            "INSERT INTO tasks(run_id,url,kind) VALUES(?,?,?)", (run, page2, "listing")
        )
        self.store.db.commit()
        kinds = []
        claim = self.store.claim

        def recorded(*args, **kwargs):
            task = claim(*args, **kwargs)
            if task:
                kinds.append(task["kind"])
            return task

        network = Network()
        with patch.object(self.store, "claim", side_effect=recorded):
            result = execute_queue(
                self.store,
                self.adapter,
                [run],
                workers=2,
                transport_factory=network.factory,
                max_requests=4,
                phase="interleaved",
            )
        self.assertEqual(["listing", "detail"], kinds[:2])
        self.assertEqual(4, result["requests_this_invocation"])
        self.assertEqual("complete", self.store.summary(run)["status"])

    def test_thread_start_failure_reaps_already_started_workers(self):
        from .parallel import FetchPool

        start = threading.Thread.start
        calls = []

        def failing_start(thread):
            calls.append(thread)
            if len(calls) == 2:
                raise OSError("worker_start_failed")
            return start(thread)

        pool = FetchPool(4, lambda: None, 0, None, threading.Event())
        with patch.object(threading.Thread, "start", failing_start):
            with self.assertRaisesRegex(OSError, "worker_start_failed"):
                pool.__enter__()
        self.assertTrue(pool.threads)
        self.assertFalse(any(thread.is_alive() for thread in pool.threads))

    def test_latest_monitor_with_workers_keeps_exact_first_page_scope(self):
        from .__main__ import main

        network = Network()
        clock = SimpleNamespace(monotonic=iter((0, 31)).__next__, sleep=lambda seconds: None)
        with (
            patch(
                "fl_parsing.__main__.HubTransport", side_effect=lambda *a, **k: network.factory()
            ),
            patch("fl_parsing.__main__.time", clock),
            patch("fl_parsing.__main__.importlib.import_module", return_value=self.adapter),
            redirect_stdout(io.StringIO()),
        ):
            code = main(
                [
                    "--db",
                    str(self.root / "cli.sqlite"),
                    "monitor",
                    "upwork",
                    "--latest-only",
                    "--workers",
                    "4",
                    "--max-requests",
                    "10",
                    "--pause",
                    "0",
                    "--cycles",
                    "2",
                    "--interval",
                    "30",
                ]
            )
        self.assertEqual(0, code)
        self.assertEqual([SOURCE, SOURCE], network.calls)

    def test_hub_transport_sessions_and_leases_belong_to_distinct_workers(self):
        run, urls = self.seed(4)
        gate = threading.Barrier(4)
        lock = threading.Lock()
        acquired, released, sessions = [], [], []

        class Hub:
            def acquire(self, **kwargs):
                with lock:
                    identity = str(len(acquired) + 1)
                    acquired.append(identity)
                return dict(
                    lease_id=identity,
                    local_proxy_url=f"http://proxy-{identity}.test:80",
                    expires_at=time.time() + 900,
                )

            def release(self, identity):
                with lock:
                    released.append(identity)

        class Response:
            status_code = 200
            headers = {}

            def __init__(self, body):
                self.body = body

            def iter_content(self, **kwargs):
                yield self.body

            def close(self):
                pass

        class Session:
            def __init__(self, **kwargs):
                self.thread = threading.get_ident()
                self.proxy = kwargs["proxies"]["https"]
                self.closed = False
                with lock:
                    sessions.append(self)

            def get(self, url, **kwargs):
                self_test.assertEqual(self.thread, threading.get_ident())
                gate.wait(timeout=5)
                return Response(url.encode())

            def close(self):
                self_test.assertEqual(self.thread, threading.get_ident())
                self.closed = True

        self_test = self
        with patch("fl_parsing.transport.requests.Session", Session):
            execute_queue(
                self.store,
                self.adapter,
                [run],
                workers=4,
                max_requests=4,
                transport_factory=lambda: HubTransport(("www.upwork.com",), hub=Hub()),
            )
        self.assertEqual(4, len({session.proxy for session in sessions}))
        self.assertEqual(4, len({session.thread for session in sessions}))
        self.assertTrue(all(session.closed for session in sessions))
        self.assertEqual(Counter(acquired), Counter(released))


if __name__ == "__main__":
    unittest.main()
