"""Global discovery/detail priorities, durable IP pacing and unknown-payment stops."""

import json
from pathlib import Path
import tempfile
import threading
import unittest

from ..model import Page, Record, Request
from ..runner import Acquisition
from ..store import Store
from ..transport import HTTPFailure
from .polite import RateGate
from .watch import SOURCE, Watch, partition_sources, run_watch


class WatchTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).parents[1] / "state/tests"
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

    def test_subsequent_sweep_reads_overlap_then_stops(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        self.head(watch, ["~02", "~01"])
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
        self.assertEqual(15, watch.state["poll_interval"])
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

    def test_unknown_paid_outcome_stops_global_worker_without_any_new_http(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HTTPFailure("Solver failed: SolverUnsettled", blocked=True, permanent=True)
        watch.accept(role, task, failed)
        calls = []
        result = run_watch(self.store, lambda: calls.append(True), workers=2, max_requests=1)
        self.assertTrue(result["fatal"])
        self.assertEqual([], calls)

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

    def test_unclassified_403_remains_a_global_stop(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HTTPFailure("HTTP 403", status_code=403, blocked=True, permanent=True)
        watch.accept(role, task, failed)
        self.assertTrue(watch.fatal)
        self.assertTrue(Watch(self.store).fatal)

    def test_private_listing_is_unavailable_without_stopping_other_details(self):
        from .details import detail_summary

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
        from ..model import ParseError
        from ..transport import HubTransport
        from .polite import PoliteTransport
        from . import parser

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
        from ..transport import HubTransport
        from .polite import PoliteTransport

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

    def test_crashed_claim_resumes_after_lease_and_saved_head_unknown_stops(self):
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
        self.assertTrue(Watch(self.store, resumed.state).fatal)

    def test_commit_before_checkpoint_crash_recovers_head_and_orphan_partition(self):
        from copy import deepcopy
        from . import parser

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
        from .polite import PoliteTransport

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
                def get(self, *args, **kwargs):
                    return next(responses)

            transport = PoliteTransport(
                ("www.upwork.com",), gate=gate, hub=object(), solver=object()
            )
            route = dict(session_report=dict(exit_ip="192.0.2.1"))
            transport.route = route
            transport.http = Session()
            transport.deadline = time.monotonic() + 900

            def solved(url):
                transport.solved = True

            with (
                patch.object(transport, "_open"),
                patch.object(transport, "_solve", side_effect=solved),
            ):
                self.assertEqual(b"body", transport.get(SOURCE)[0])
            self.assertIs(route, transport.route)
            self.assertEqual(2, gate.calls)
            self.assertEqual(1, gate.results)
