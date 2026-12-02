"""Durability, dependency scheduling, pacing and isolation for the FH watch."""

from contextlib import closing, contextmanager, nullcontext
from copy import deepcopy
from datetime import datetime, timezone
import base64
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from ..artifacts import run_lock
from ..model import Page
from ..transport import HTTPFailure
from ..store import LostClaim
from . import parser
from .http import fetch_session
from .shot_project import parse_project
from .shots import shot_pool
from .test_http import Transport, response
from .watch import (
    PoliteTransport,
    RequestGate,
    RouteCoolingDown,
    ReleaseUnknown,
    SolveHubClient,
    SourceHubClient,
    capture_complete,
    failure_info,
    public_url,
    run,
)
from .watch_store import WatchStore, children, entity

DATA = Path(__file__).with_name("tests") / "data"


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

    def test_explicit_schema_repair_preserves_original_and_allows_later_refresh(self):
        original = self.failed_profile()
        replacement = self.queue.replace_schema_failure(original)
        self.assertNotEqual(replacement, original["id"])
        self.assertEqual(self.queue.replace_schema_failure(original), replacement)
        row = self.queue.store.db.execute(
            "SELECT * FROM tasks WHERE id=?", (replacement,)
        ).fetchone()
        self.assertEqual((row["status"], row["attempts"]), ("pending", 0))
        self.assertNotEqual(row["run_id"], original["run_id"])
        audit = self.queue.store.db.execute(
            "SELECT original_json FROM fh_watch_replacements"
        ).fetchone()
        self.assertEqual(json.loads(audit[0]), original)
        self.assertFalse(self.queue.wanted(original["url"]))
        job = self.queue.next_job()
        self.assertEqual(job["task"]["id"], replacement)
        self.queue.store.finish(job["task"], Page([], []), b"accepted")
        self.assertTrue(self.queue.wanted(original["url"]))
        self.assertEqual(
            dict(
                self.queue.store.db.execute(
                    "SELECT * FROM tasks WHERE id=?", (original["id"],)
                ).fetchone()
            ),
            original,
        )
        self.seed(original["url"])
        unknown = self.queue.next_job()["task"]
        self.queue.fail(unknown, {"reason": "watch_acquire_unknown", "blocked": True})
        self.assertFalse(self.queue.wanted(original["url"]))

    def test_schema_repair_rejects_changed_snapshot_and_other_failure_classes(self):
        original = self.failed_profile()
        changed = {**original, "attempts": original["attempts"] + 1}
        with self.assertRaisesRegex(ValueError, "snapshot_changed"):
            self.queue.replace_schema_failure(changed)
        for reason in ("watch_payment_unknown", "watch_acquire_unknown", "watch_interrupted"):
            with self.queue.store.db:
                self.queue.store.db.execute(
                    "UPDATE tasks SET error=? WHERE id=?", (reason, original["id"])
                )
            current = dict(
                self.queue.store.db.execute(
                    "SELECT * FROM tasks WHERE id=?", (original["id"],)
                ).fetchone()
            )
            with self.assertRaisesRegex(ValueError, "requires_failed_profile"):
                self.queue.replace_schema_failure(current)
        self.assertEqual(
            self.queue.store.db.execute("SELECT count(*) FROM fh_watch_replacements").fetchone()[0],
            0,
        )

    def test_schema_repair_rolls_back_job_creation_if_audit_cannot_commit(self):
        original = self.failed_profile()
        before = [
            self.queue.store.db.execute("SELECT count(*) FROM " + table).fetchone()[0]
            for table in ("tasks", "runs")
        ]
        with self.queue.store.db:
            self.queue.store.db.execute(
                "CREATE TRIGGER reject_repair BEFORE INSERT ON fh_watch_replacements "
                "BEGIN SELECT RAISE(ABORT,'audit unavailable'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.queue.replace_schema_failure(original)
        after = [
            self.queue.store.db.execute("SELECT count(*) FROM " + table).fetchone()[0]
            for table in ("tasks", "runs")
        ]
        self.assertEqual(after, before)
        self.assertEqual(
            self.queue.store.db.execute("SELECT count(*) FROM fh_watch_priority").fetchone()[0], 0
        )

    def interrupted_profile(self):
        data = json.loads((DATA / "freelancer-data.json").read_text(encoding="utf-8"))
        self.seed(data["url"])
        task = self.queue.next_job()["task"]
        self.queue.fail(task, {"reason": "watch_interrupted", "blocked": True})
        return dict(
            self.queue.store.db.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
        )

    def test_explicit_interrupted_repair_preserves_old_attempt_and_new_run(self):
        original = self.interrupted_profile()
        replacement = self.queue.replace_interrupted_profile(original)
        self.assertEqual(self.queue.replace_interrupted_profile(original), replacement)
        new = self.queue.store.db.execute(
            "SELECT * FROM tasks WHERE id=?", (replacement,)
        ).fetchone()
        self.assertNotEqual(new["run_id"], original["run_id"])
        self.assertEqual((new["status"], new["attempts"]), ("pending", 0))
        self.assertFalse(self.queue.wanted(original["url"]))
        data = json.loads((DATA / "freelancer-data.json").read_text(encoding="utf-8"))
        job = self.queue.next_job()
        self.assertEqual(job["task"]["id"], replacement)
        self.queue.finish_entity(job, data)
        self.assertEqual(
            dict(
                self.queue.store.db.execute(
                    "SELECT * FROM tasks WHERE id=?", (original["id"],)
                ).fetchone()
            ),
            original,
        )
        self.assertEqual(
            self.queue.store.db.execute(
                "SELECT status FROM tasks WHERE id=?", (replacement,)
            ).fetchone()[0],
            "done",
        )
        with closing(sqlite3.connect(self.database)) as native:
            self.assertEqual(
                native.execute(
                    "SELECT count(*) FROM freelancers WHERE url=? AND data_json IS NOT NULL",
                    (original["url"],),
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                native.execute("SELECT count(*) FROM acquisition_receipts").fetchone()[0], 1
            )

    def test_completed_repair_chain_survives_restart_and_keeps_other_unknown(self):
        original = self.failed_profile()
        middle = self.queue.replace_schema_failure(original)
        task = self.queue.next_job()["task"]
        self.assertEqual(task["id"], middle)
        self.queue.fail(task, {"reason": "watch_interrupted", "blocked": True})
        snapshot = dict(
            self.queue.store.db.execute("SELECT * FROM tasks WHERE id=?", (middle,)).fetchone()
        )
        final = self.queue.replace_interrupted_profile(snapshot)
        self.queue.close()
        self.queue = WatchStore(self.folder, self.database)
        self.addCleanup(self.queue.close)
        self.assertFalse(self.queue.wanted(original["url"]))
        task = self.queue.next_job()["task"]
        self.assertEqual(task["id"], final)
        self.queue.store.finish(task, Page([], []), b"accepted")
        self.assertTrue(self.queue.wanted(original["url"]))
        for pinned in (original, snapshot):
            self.assertEqual(
                dict(
                    self.queue.store.db.execute(
                        "SELECT * FROM tasks WHERE id=?", (pinned["id"],)
                    ).fetchone()
                ),
                pinned,
            )
        self.seed(original["url"])
        unknown = self.queue.next_job()["task"]
        self.queue.fail(unknown, {"reason": "watch_payment_unknown", "blocked": True})
        self.assertFalse(self.queue.wanted(original["url"]))

    def test_interrupted_repair_rejects_changed_snapshot_and_other_unknown(self):
        original = self.interrupted_profile()
        with self.assertRaisesRegex(ValueError, "snapshot_changed"):
            self.queue.replace_interrupted_profile({**original, "attempts": 100})
        for reason in (
            "watch_payment_unknown",
            "watch_acquire_unknown",
            "watch_release_unknown",
            "watch_schema",
        ):
            with self.queue.store.db:
                self.queue.store.db.execute(
                    "UPDATE tasks SET error=? WHERE id=?", (reason, original["id"])
                )
            snapshot = dict(
                self.queue.store.db.execute(
                    "SELECT * FROM tasks WHERE id=?", (original["id"],)
                ).fetchone()
            )
            with self.assertRaisesRegex(ValueError, "requires_interrupted_profile"):
                self.queue.replace_interrupted_profile(snapshot)
        self.assertEqual(
            self.queue.store.db.execute("SELECT count(*) FROM fh_watch_replacements").fetchone()[0],
            0,
        )

    def test_interrupted_repair_rejects_saved_capture_for_offline_recovery(self):
        original = self.interrupted_profile()
        capture = self.queue.capture_path(original)
        capture.parent.mkdir(parents=True, exist_ok=True)
        capture.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "capture_requires_recovery"):
            self.queue.replace_interrupted_profile(original)

    def test_interrupted_repair_rolls_back_if_audit_cannot_commit(self):
        original = self.interrupted_profile()
        with self.queue.store.db:
            self.queue.store.db.execute(
                "CREATE TRIGGER reject_repair BEFORE INSERT ON fh_watch_replacements "
                "BEGIN SELECT RAISE(ABORT,'audit unavailable'); END"
            )
        before = self.queue.store.db.execute("SELECT count(*) FROM tasks").fetchone()[0]
        with self.assertRaises(sqlite3.IntegrityError):
            self.queue.replace_interrupted_profile(original)
        self.assertEqual(
            self.queue.store.db.execute("SELECT count(*) FROM tasks").fetchone()[0], before
        )
        self.assertEqual(
            self.queue.store.db.execute("SELECT count(*) FROM fh_watch_focus").fetchone()[0], 0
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
        self.queue.fail(job["task"], {"reason": "watch_payment_unknown", "blocked": True})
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

    def test_operator_focus_precedes_other_lanes_but_keeps_retry_deadlines(self):
        original = self.failed_profile()
        self.seed(project()["url"])
        replacement = self.queue.replace_schema_failure(original)
        selected = self.queue.next_job()
        self.assertEqual(selected["task"]["id"], replacement)
        self.queue.fail(selected["task"], {"reason": "watch_network", "retry_after": 60})
        self.queue.retry_due()
        self.assertEqual(self.queue.next_job()["kind"], "project")

    def test_operator_focus_survives_restart_without_releasing_unknown(self):
        original = self.failed_profile()
        self.seed(project()["url"])
        replacement = self.queue.replace_schema_failure(original)
        self.queue.close()
        self.queue = WatchStore(self.folder, self.database)
        self.addCleanup(self.queue.close)
        selected = self.queue.next_job()
        self.assertEqual(selected["task"]["id"], replacement)
        self.queue.fail(selected["task"], {"reason": "watch_payment_unknown", "blocked": True})
        self.assertEqual(self.queue.next_job()["kind"], "project")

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

    def test_api_acquire_uncertainty_has_short_budget_and_keeps_same_request_id(self):
        from session_provider import VPNHubAcquisitionUnknown

        clock = [0.0]
        payloads = []
        hub = SourceHubClient()

        def ambiguous(method, path, payload):
            self.assertEqual((method, path), ("POST", "/v1/lease-requests"))
            payloads.append(payload.copy())
            raise TimeoutError()

        def sleep(seconds):
            clock[0] += seconds

        with (
            patch.object(hub, "call", side_effect=ambiguous),
            patch("time.monotonic", side_effect=lambda: clock[0]),
            patch("time.sleep", side_effect=sleep),
        ):
            with self.assertRaises(VPNHubAcquisitionUnknown) as raised:
                hub.acquire(
                    allowed_domains=parser.DOMAINS, wait_seconds=15, maintenance_wait_seconds=0
                )
        self.assertEqual(clock[0], 60)
        self.assertGreater(len(payloads), 1)
        self.assertEqual({value["request_id"] for value in payloads}, {raised.exception.request_id})
        self.assertTrue(all(not value["external"] for value in payloads))
        self.assertTrue(all(value["allowed_domains"] == list(parser.DOMAINS) for value in payloads))

    def test_unknown_api_acquire_does_not_block_later_independent_poll(self):
        self.assert_independent_api_poll("watch_acquire_unknown")

    def test_unknown_api_release_does_not_block_later_independent_poll(self):
        self.assert_independent_api_poll("watch_release_unknown")

    def assert_independent_api_poll(self, reason):
        first = self.queue.discovery_task(60)
        self.queue.fail(first, {"reason": reason, "blocked": True})
        before = tuple(
            self.queue.store.db.execute("SELECT * FROM tasks WHERE id=?", (first["id"],)).fetchone()
        )
        self.assertIsNone(self.queue.discovery_task(60))
        with self.queue.store.db:
            self.queue.store.db.execute("UPDATE runs SET started_at=started_at-61")
        later = self.queue.discovery_task(60)
        self.assertIsNotNone(later)
        self.assertNotEqual(later["id"], first["id"])
        self.assertNotEqual(later["run_id"], first["run_id"])
        self.assertEqual(later["attempts"], 1)
        after = tuple(
            self.queue.store.db.execute("SELECT * FROM tasks WHERE id=?", (first["id"],)).fetchone()
        )
        self.assertEqual(after, before)

    def test_unknown_api_schema_stays_explicit_and_blocks_another_poll(self):
        first = self.queue.discovery_task(60)
        self.queue.fail(first, {"reason": "watch_schema"})
        with self.queue.store.db:
            self.queue.store.db.execute("UPDATE runs SET started_at=started_at-61")
        self.assertIsNone(self.queue.discovery_task(60))

    def test_solver_failure_keeps_public_cause_and_original_response(self):
        from types import SimpleNamespace
        from session_provider import ResourceSessionError

        class Resource:
            challenge_status = {"attempted": False, "solver_ready": False}

            def __enter__(self):
                raise ResourceSessionError("resource_context_binding_invalid")

            def __exit__(self, *args):
                return False

        solver = SimpleNamespace(domains=("freelancehunt.com",), terminal_errors=())
        transport = PoliteTransport(("freelancehunt.com",), None, solver=solver)
        with patch("session_provider.ResourceSession", return_value=Resource()):
            with self.assertRaises(HTTPFailure) as raised:
                transport._solve("https://freelancehunt.com/project/test/1.html")
        error = raised.exception
        # No paid submission started, so a later independent attempt is allowed.
        self.assertEqual(str(error), "Solver failed: ResourceSessionError before submission")
        error.body, error.status_code = b"original challenge bytes", 403
        failure = failure_info(error, self.folder)
        self.assertEqual(failure["reason"], "watch_solver_known_failure")
        self.assertEqual(failure["retry_after"], 300)
        self.assertEqual((self.folder / failure["body_path"]).read_bytes(), error.body)
        paths = list((self.folder / "failures").glob("*.solver.json"))
        self.assertEqual(len(paths), 1)
        metadata = json.loads(paths[0].read_text(encoding="utf-8"))
        self.assertEqual(metadata["cause_type"], "ResourceSessionError")
        self.assertEqual(metadata["cause_code"], "resource_context_binding_invalid")
        self.assertIsNone(metadata["submission_attempted"])
        self.assertEqual(metadata["body_path"], failure["body_path"])
        original = paths[0].read_bytes()
        failure_info(error, self.folder)
        self.assertEqual(paths[0].read_bytes(), original)

    def test_resource_session_failure_after_submission_stays_unresolved(self):
        from types import SimpleNamespace
        from session_provider import ResourceSessionError

        class Resource:
            challenge_status = {"attempted": True, "solver_ready": False}

            def __enter__(self):
                raise ResourceSessionError("resource_context_binding_invalid")

            def __exit__(self, *args):
                return False

        solver = SimpleNamespace(domains=("freelancehunt.com",), terminal_errors=())
        transport = PoliteTransport(("freelancehunt.com",), None, solver=solver)
        with patch("session_provider.ResourceSession", return_value=Resource()):
            with self.assertRaises(HTTPFailure) as raised:
                transport._solve("https://freelancehunt.com/project/test/1.html")
        self.assertEqual(str(raised.exception), "Solver failed: ResourceSessionError")
        failure = failure_info(raised.exception, self.folder)
        self.assertEqual(failure["reason"], "watch_solver_unresolved")
        self.assertIsNone(failure["retry_after"])

    def test_solver_failure_provenance_does_not_keep_private_exception_text(self):
        from session_provider import SolverError

        try:
            try:
                raise SolverError("https://user:PRIVATE_PASSWORD@proxy.invalid/?key=PRIVATE_KEY")
            except SolverError:
                raise HTTPFailure(
                    "Solver failed: SolverError: ERROR_BAD_PROXY", body=b"challenge"
                ) from None
        except HTTPFailure as error:
            failure_info(error, self.folder)
        paths = list((self.folder / "failures").glob("*.solver.json"))
        self.assertEqual(len(paths), 1)
        metadata = json.loads(paths[0].read_text(encoding="utf-8"))
        self.assertEqual(metadata["cause_type"], "SolverError")
        self.assertIsNone(metadata["cause_code"])
        self.assertEqual(metadata["provider_error"], "ERROR_BAD_PROXY")
        self.assertNotIn("PRIVATE", paths[0].read_text(encoding="utf-8"))

    def test_local_solver_slot_timeout_waits_instead_of_quarantine(self):
        from session_provider import SolverError

        def wrapped(cause):
            try:
                try:
                    raise cause
                except SolverError:
                    raise HTTPFailure(
                        "Solver failed: SolverError",
                        body=b"challenge",
                        status_code=403,
                        blocked=True,
                        permanent=True,
                    ) from None
            except HTTPFailure as error:
                return error

        failure = failure_info(wrapped(SolverError("solver_queue_timeout")), self.folder)
        self.assertEqual(failure["reason"], "watch_solver_wait")
        self.assertEqual(failure["retry_after"], 60)
        self.assertFalse(failure["blocked"])
        self.assertEqual(failure["solver_reason"], "solver_queue_timeout")
        # Any other generic solver failure keeps the previous quarantine.
        for cause in (SolverError("solver_deadline_exceeded"), SolverError("private")):
            other = failure_info(wrapped(cause), self.folder)
            self.assertEqual(other["reason"], "watch_solver_unresolved")
            self.assertTrue(other["blocked"])
            self.assertIsNone(other["retry_after"])
        attempted = SolverError("solver_queue_timeout")
        attempted.submission_attempted = True
        self.assertEqual(
            failure_info(wrapped(attempted), self.folder)["reason"], "watch_solver_unresolved"
        )

    def test_solve_leases_exclude_unsolvable_route_families_only(self):
        from session_provider import VPNHubClient

        calls = []
        with patch.object(
            VPNHubClient, "acquire", lambda self, *a, **o: calls.append(o) or {"lease_id": "x"}
        ):
            client = SolveHubClient()
            client.acquire(provider="auto", external=True)
            client.acquire(provider="auto", external=False)
            client.acquire(provider="auto", external=True, exclude=("other",))
        self.assertEqual(calls[0]["exclude"], ("hide-me-switzerland", "proton", "warp"))
        self.assertNotIn("exclude", calls[1])
        self.assertEqual(calls[2]["exclude"], ("other",))

    def test_changed_http_session_lease_retries_with_new_session(self):
        for message in ("hub_lease_expired", "http_session_lease_changed"):
            failure = failure_info(RuntimeError(message), self.folder)
            self.assertEqual(failure["reason"], "watch_lease_expired")
            self.assertEqual(failure["retry_after"], 30)
        self.assertEqual(failure_info(RuntimeError("other"), self.folder)["reason"], "watch_schema")

    def test_unresolved_attempt_allows_later_request_without_reclassifying_legacy(self):
        from session_provider import SolverAttemptUnresolved, SolverUnsettled

        for error in (
            SolverAttemptUnresolved("private"),
            HTTPFailure("Solver failed: SolverAttemptUnresolved", status_code=403, blocked=True),
        ):
            with self.subTest(error=type(error).__name__):
                failure = failure_info(error, self.folder)
                self.assertEqual(failure["reason"], "watch_solver_attempt_unresolved")
                self.assertEqual(failure["solver_reason"], "attempt_unresolved")
                self.assertEqual(failure["retry_after"], 300)
                self.assertFalse(failure["blocked"])
        for error in (
            SolverUnsettled("private"),
            HTTPFailure("Solver failed: SolverAttemptUnresolved: unverified"),
        ):
            self.assertIsNone(failure_info(error, self.folder)["retry_after"])

    def test_public_unresolved_type_keeps_exact_transport_literal(self):
        from types import SimpleNamespace
        from session_provider import SolverAttemptUnresolved

        class Resource:
            challenge_status = {"attempted": True, "solver_ready": False}

            def __enter__(self):
                raise SolverAttemptUnresolved("private")

            def __exit__(self, *args):
                return False

        solver = SimpleNamespace(domains=("freelancehunt.com",), terminal_errors=())
        transport = PoliteTransport(("freelancehunt.com",), None, solver=solver)
        with patch("session_provider.ResourceSession", return_value=Resource()):
            with self.assertRaises(HTTPFailure) as raised:
                transport._solve("https://freelancehunt.com/project/test/1.html")
        self.assertEqual(str(raised.exception), "Solver failed: SolverAttemptUnresolved")
        self.assertEqual(
            failure_info(raised.exception, self.folder)["reason"],
            "watch_solver_attempt_unresolved",
        )
        self.assertTrue(transport.solved)

    def test_unresolved_attempt_history_survives_later_success(self):
        from session_provider import SolverAttemptUnresolved, SolverUnsettled

        data = project()
        self.seed("https://freelancehunt.com/employer/history_unknown.html")
        legacy = self.queue.next_job()
        self.queue.fail(legacy["task"], failure_info(SolverUnsettled("private"), self.folder))
        self.seed(data["url"])
        job = self.queue.next_job()
        self.queue.fail(job["task"], failure_info(SolverAttemptUnresolved("private"), self.folder))
        path = self.folder / "unknown-attempts" / f"{job['task']['id']}-1.json"
        saved = path.read_bytes()
        record = json.loads(saved)["record"]
        self.assertEqual(record["outcome"], "unknown")
        self.assertFalse(record["automatic_original_retry"])
        self.assertTrue(record["independent_requests_allowed"])
        self.queue.retry_due()
        self.assertIsNone(self.queue.next_job())
        with self.queue.store.db:
            self.queue.store.db.execute("UPDATE tasks SET ready_at=0")
        self.queue.retry_due()
        retried = self.queue.next_job()
        self.assertEqual(retried["task"]["id"], job["task"]["id"])
        self.assertEqual(retried["task"]["attempts"], 2)
        self.queue.finish_entity(retried, data)
        self.assertEqual(path.read_bytes(), saved)
        row = self.queue.store.db.execute(
            "SELECT status,error FROM tasks WHERE id=?", (legacy["task"]["id"],)
        ).fetchone()
        self.assertEqual(tuple(row), ("blocked", "watch_payment_unknown"))

    def test_unresolved_history_write_failure_does_not_admit_a_retry(self):
        from session_provider import SolverAttemptUnresolved

        self.seed(project()["url"])
        job = self.queue.next_job()
        with patch("fl_parsing.freelancehunt.watch_store.write_json", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                self.queue.fail(
                    job["task"], failure_info(SolverAttemptUnresolved("private"), self.folder)
                )
        row = self.queue.store.db.execute(
            "SELECT status FROM tasks WHERE id=?", (job["task"]["id"],)
        ).fetchone()
        self.assertEqual(row[0], "running")
        self.assertIsNone(self.queue.next_job())

    def test_unresolved_attempt_closes_worker_session_before_next_independent_job(self):
        from session_provider import SolverAttemptUnresolved

        opened, closed, requests = [], [], []

        @contextmanager
        def session(**options):
            number = len(opened)
            opened.append(number)

            def collect(target, **kwargs):
                requests.append((number, target))
                if target == "uncertain":
                    raise SolverAttemptUnresolved("private")
                self.assertEqual(closed, [0])
                return target

            try:
                yield collect
            finally:
                closed.append(number)

        with patch("fl_parsing.freelancehunt.shots.shot_session", side_effect=session):
            with shot_pool(
                workers=1,
                recycle_on_error=True,
                on_failure=lambda number, job, error: failure_info(error, self.folder),
            ) as collect:
                events = list(
                    collect(
                        [
                            {"kind": "employer", "target": "uncertain"},
                            {"kind": "employer", "target": "next"},
                        ]
                    )
                )
        self.assertEqual(events[0]["failure"]["reason"], "watch_solver_attempt_unresolved")
        self.assertEqual(requests, [(0, "uncertain"), (1, "next")])
        self.assertEqual(closed, [0, 1])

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
        self.assertIsNone(failure["retry_after"])
        self.assertEqual(failure["reason"], "watch_schema")
        self.seed(project()["url"])
        job = self.queue.next_job()
        self.queue.fail(job["task"], failure)
        self.queue.retry_due()
        row = self.queue.store.db.execute(
            "SELECT status,error FROM tasks WHERE id=?", (job["task"]["id"],)
        ).fetchone()
        self.assertEqual(tuple(row), ("failed", "watch_schema"))

    def test_typed_credential_bootstrap_wait_retries_without_reclassifying_unknown(self):
        from session_provider import (
            CredentialError,
            SolverCredentialsUnavailable,
            SolverUnsettled,
        )

        failure = failure_info(SolverCredentialsUnavailable(), self.folder)
        self.assertEqual(failure["reason"], "watch_solver_wait")
        self.assertEqual(failure["retry_after"], 60)
        self.assertIsNone(failure["solver_reason"])
        self.assertIsNone(failure["http_status"])
        self.assertFalse(failure["blocked"])
        self.seed(project()["url"])
        job = self.queue.next_job()
        self.queue.fail(job["task"], failure)
        self.queue.retry_due()
        self.assertIsNone(self.queue.next_job())
        with self.queue.store.db:
            self.queue.store.db.execute("UPDATE tasks SET ready_at=0")
        self.queue.retry_due()
        self.assertEqual(self.queue.next_job()["task"]["id"], job["task"]["id"])
        unknown = failure_info(SolverUnsettled("private"), self.folder)
        self.assertEqual(unknown["reason"], "watch_payment_unknown")
        self.assertIsNone(unknown["retry_after"])
        legacy = failure_info(CredentialError("private"), self.folder)
        self.assertEqual(legacy["reason"], "watch_schema")
        self.assertIsNone(legacy["retry_after"])

    def test_claim_keepalive_after_sleep_preserves_attempt_and_rejects_changed_owner(self):
        self.seed(project()["url"])
        task = self.queue.next_job()["task"]
        original_attempt = task["attempts"]
        now = task["lease_until"] + 7200
        self.queue.keep_claim(task, now=now)
        row = self.queue.store.db.execute(
            "SELECT * FROM tasks WHERE id=?", (task["id"],)
        ).fetchone()
        self.assertEqual(row["attempts"], original_attempt)
        self.assertEqual(row["lease_until"], task["lease_until"])
        self.assertGreater(task["lease_until"], now)
        with self.queue.store.db:
            self.queue.store.db.execute(
                "UPDATE tasks SET owner='another' WHERE id=?", (task["id"],)
            )
        with self.assertRaises(LostClaim):
            self.queue.keep_claim(task, now=task["lease_until"] + 1)

    def test_crash_recovery_quarantines_uncaptured_calls_and_keeps_new_api_polls_possible(self):
        source = self.queue.discovery_task(60)
        self.seed(project()["url"])
        detail = self.queue.next_job()["task"]
        self.queue.recover()
        for task in (source, detail):
            row = self.queue.store.db.execute(
                "SELECT status,error FROM tasks WHERE id=?", (task["id"],)
            ).fetchone()
            self.assertEqual(tuple(row), ("blocked", "watch_interrupted"))
        self.assertIsNone(self.queue.next_job())
        with self.queue.store.db:
            self.queue.store.db.execute("UPDATE runs SET started_at=0")
        fresh = self.queue.discovery_task(60)
        self.assertNotEqual(fresh["id"], source["id"])
        self.assertEqual(fresh["attempts"], 1)

    def test_actual_api_source_seeds_html_jobs_without_confusing_sources_and_details(self):
        body = (
            Path(__file__)
            .with_name("tests")
            .joinpath("api-samples/projects_list_192.json")
            .read_bytes()
        )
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
            count = db.execute("SELECT count(*) FROM records").fetchone()[0]
        self.queue.recover()
        recovered = self.queue.next_job()
        self.assertEqual(recovered["task"]["id"], job["task"]["id"])
        self.queue.finish_entity(recovered)
        with closing(sqlite3.connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM records").fetchone()[0], count)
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
        transport = Transport({raw["url"]: response(body)})
        with fetch_session(transport=transport) as fetch:
            capture = fetch(raw["url"])
        self.assertEqual(base64.b64decode(capture["body_b64"]), body)
        self.assertEqual(parse_project(capture)["project_id"], 1657908)

    def test_accepted_challenge_evidence_requires_success_on_the_same_lease(self):
        from types import SimpleNamespace

        url = project()["url"]
        body = b"<html><main>Accepted document</main></html>"
        transport = PoliteTransport(("freelancehunt.com",), None)
        transport.solver = SimpleNamespace(domains=("freelancehunt.com",))
        transport.route = {"lease_id": "one-owned-lease"}
        transport._challenge_response = (b"original challenge", 403, url, {})
        with patch(
            "fl_parsing.freelancehunt.watch.HubTransport._solve", return_value=(body, 200, url)
        ):
            self.assertEqual(transport._solve(url), (body, 200, url))
        evidence = transport.challenge_acceptance
        self.assertTrue(evidence["same_lease"])
        self.assertEqual(evidence["challenge_http_status"], 403)
        self.assertEqual(evidence["accepted_http_status"], 200)
        self.assertEqual(evidence["accepted_sha256"], sha256(body).hexdigest())
        self.assertNotIn("one-owned-lease", json.dumps(evidence))
        with patch(
            "fl_parsing.freelancehunt.watch.HubTransport.get", return_value=(body, 200, url)
        ):
            transport.get(url)
        self.assertIsNone(transport.challenge_acceptance)

        def changed_route(target):
            transport.route = {"lease_id": "another-lease"}
            return body, 200, target

        with patch("fl_parsing.freelancehunt.watch.HubTransport._solve", side_effect=changed_route):
            transport._solve(url)
        self.assertIsNone(transport.challenge_acceptance)

    def test_unknown_payment_and_acquire_are_never_reactivated_on_http_403(self):
        for text in ("Solver failed: SolverUnsettled", "Hub lease acquisition outcome unknown"):
            failure = failure_info(
                HTTPFailure(text, status_code=403, blocked=True, permanent=True), self.folder
            )
            self.assertIsNone(failure["retry_after"])
            self.seed(project()["url"])
            job = self.queue.next_job()
            self.queue.fail(job["task"], failure)
        self.queue.store.db.execute("UPDATE tasks SET ready_at=0")
        self.queue.store.db.commit()
        self.queue.retry_due()
        self.assertIsNone(self.queue.next_job())

    def test_pre_submit_solver_block_waits_without_becoming_an_unknown_payment(self):
        from session_provider import SolverAdmissionBlocked

        direct = failure_info(SolverAdmissionBlocked(), self.folder)
        self.assertEqual(direct["reason"], "watch_solver_wait")
        failure = failure_info(
            HTTPFailure("Solver failed: SolverAdmissionBlocked", status_code=403, blocked=True),
            self.folder,
        )
        self.assertEqual(failure["reason"], "watch_solver_wait")
        self.assertEqual(failure["retry_after"], 60)
        self.assertEqual(failure["solver_reason"], "previous_task_unsettled")
        self.seed(project()["url"])
        job = self.queue.next_job()
        self.queue.fail(job["task"], failure)
        self.queue.retry_due()
        self.assertIsNone(self.queue.next_job())
        self.queue.store.db.execute("UPDATE tasks SET ready_at=0")
        self.queue.store.db.commit()
        self.queue.retry_due()
        retried = self.queue.next_job()
        self.assertEqual(retried["task"]["id"], job["task"]["id"])
        self.assertEqual(retried["task"]["attempts"], 2)

    def test_network_and_target_cooldown_preserve_attempts_and_cannot_retry_early(self):
        self.seed(project()["url"])
        job = self.queue.next_job()
        self.queue.fail(
            job["task"], failure_info(HTTPFailure("HTTP 403", status_code=403), self.folder)
        )
        self.queue.retry_due()
        self.assertIsNone(self.queue.next_job())
        self.queue.store.db.execute("UPDATE tasks SET ready_at=0")
        self.queue.store.db.commit()
        self.queue.retry_due()
        retried = self.queue.next_job()
        self.assertEqual(retried["task"]["id"], job["task"]["id"])
        self.assertEqual(retried["task"]["attempts"], 2)

    def test_short_submission_window_waits_without_quarantining_unsubmitted_work(self):
        from session_provider import SolverSubmissionWindowTooShort

        for error in (
            SolverSubmissionWindowTooShort(),
            HTTPFailure(
                "Solver failed: SolverSubmissionWindowTooShort", status_code=403, blocked=True
            ),
        ):
            with self.subTest(type=type(error).__name__):
                failure = failure_info(error, self.folder)
                self.assertEqual(failure["reason"], "watch_lease_expired")
                self.assertEqual(failure["solver_reason"], "lease_too_short")
                self.assertEqual(failure["retry_after"], 30)
        self.seed(project()["url"])
        job = self.queue.next_job()
        self.queue.fail(job["task"], failure)
        self.queue.retry_due()
        self.assertIsNone(self.queue.next_job())
        self.queue.store.db.execute("UPDATE tasks SET ready_at=0")
        self.queue.store.db.commit()
        self.queue.retry_due()
        self.assertEqual(self.queue.next_job()["task"]["id"], job["task"]["id"])

    def test_known_maintenance_returns_claim_without_burning_an_attempt(self):
        self.seed(project()["url"])
        job = self.queue.next_job()
        self.queue.fail(job["task"], {"reason": "watch_maintenance", "retry_after": 30})
        row = self.queue.store.db.execute(
            "SELECT status,attempts,owner,lease_until,ready_at,error FROM tasks WHERE id=?",
            (job["task"]["id"],),
        ).fetchone()
        self.assertEqual(tuple(row[:4]), ("pending", 0, None, None))
        self.assertGreater(row[4], time.time())
        self.assertIsNone(row[5])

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
        from ..model import Request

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
        from ..model import Request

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

    def test_release_failure_is_quarantined_even_after_a_received_http_200(self):
        transport = PoliteTransport(("freelancehunt.com",), None)
        with patch("fl_parsing.transport.HubTransport.close", side_effect=TimeoutError("private")):
            with self.assertRaises(ReleaseUnknown) as raised:
                transport.close()
        raised.exception.body = b"original body"
        raised.exception.status_code = 200
        failure = failure_info(raised.exception, self.folder)
        self.assertEqual(failure["reason"], "watch_release_unknown")
        self.assertIsNone(failure["retry_after"])
        self.assertEqual((self.folder / failure["body_path"]).read_bytes(), b"original body")

    def test_process_lock_prevents_second_controller(self):
        with run_lock(self.folder):
            with self.assertRaises(OSError):
                with run_lock(self.folder):
                    self.fail("second writer admitted")


class PoolLifecycleTests(unittest.TestCase):
    def run_with_status_fault(self, folder, winerror):
        from . import watch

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
            patch("fl_parsing.freelancehunt.watch.PoliteTransport", Source),
            patch("fl_parsing.freelancehunt.watch.shot_pool", side_effect=pool),
            patch("fl_parsing.freelancehunt.watch.telemetry.reporter", return_value=None),
            patch("fl_parsing.freelancehunt.watch.time.monotonic", side_effect=lambda: clock[0]),
            patch("fl_parsing.freelancehunt.watch.write_json", side_effect=publish),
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

    def test_api_recovers_from_a_long_outage_without_a_sixteen_minute_retry_delay(self):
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

        area = Path(__file__).resolve().parents[1] / "state"
        with tempfile.TemporaryDirectory(dir=area) as tmp:
            folder, database = Path(tmp) / "watch", Path(tmp) / "native.sqlite"
            queue = WatchStore(folder, database)
            queue.store.start(parser.NAME, parser.start_url())
            with queue.store.db:
                queue.store.db.execute("UPDATE tasks SET attempts=20")
            queue.close()
            with (
                patch("fl_parsing.freelancehunt.watch.PoliteTransport", Source),
                patch("fl_parsing.freelancehunt.watch.shot_pool", side_effect=pool),
                patch("fl_parsing.freelancehunt.watch.telemetry.reporter", return_value=None),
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
            self.assertGreater(ready, time.time())
            self.assertLessEqual(ready, time.time() + 60)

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
                patch("fl_parsing.freelancehunt.watch.PoliteTransport", Source),
                patch("fl_parsing.freelancehunt.watch.shot_pool", side_effect=pool),
                patch("fl_parsing.freelancehunt.watch.telemetry.reporter", return_value=None),
                patch("fl_parsing.freelancehunt.watch.time.time", side_effect=lambda: wall[0]),
            ):
                state = run(
                    folder=folder, database=database, workers=1, stop_requested=lambda: stopped[0]
                )
            self.assertFalse(state["fatal"])
            with closing(sqlite3.connect(folder / "queue.sqlite")) as db:
                self.assertEqual(db.execute("SELECT max(attempts) FROM tasks").fetchone()[0], 1)

    def test_api_unknown_release_stops_controller_without_repeating_close(self):
        calls, closed = [], []

        class Source:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def get(self, url):
                calls.append(url)
                return b'{"data": []}', 200, url

            def __exit__(self, *args):
                closed.append(threading.get_ident())
                raise ReleaseUnknown()

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "watch"
            with (
                patch("fl_parsing.freelancehunt.watch.PoliteTransport", Source),
                patch("fl_parsing.freelancehunt.watch.telemetry.reporter", return_value=None),
            ):
                with self.assertRaises(ReleaseUnknown):
                    run(
                        folder=folder,
                        database=Path(tmp) / "db.sqlite",
                        workers=1,
                        stop_requested=lambda: bool(calls),
                    )
            state = json.loads((folder / "process.json").read_text(encoding="utf-8"))
            self.assertFalse(state["running"])
            self.assertTrue(state["fatal"])
        self.assertEqual(len(closed), 1)
        self.assertNotEqual(closed[0], threading.get_ident())

    def test_api_pages_reuse_one_owned_context_and_close_on_its_worker(self):
        opened, closed, calls = [], [], []
        fail_once = False

        class Source:
            def __init__(self, *args, **kwargs):
                if not isinstance(kwargs["hub"], SourceHubClient):
                    raise AssertionError("source must use its bounded recovery client")

            def __enter__(self):
                opened.append(threading.get_ident())
                self.closed = False
                return self

            def __exit__(self, *args):
                self.closed = True
                closed.append(threading.get_ident())

            def get(self, url):
                if self.closed:
                    raise AssertionError("closed source reused")
                calls.append((threading.get_ident(), url))
                if fail_once and len(calls) == 2:
                    raise HTTPFailure("Solver route network failure")
                body = {
                    "data": [
                        {
                            "id": len(calls),
                            "type": "project",
                            "attributes": {"name": "test"},
                            "links": {
                                "self": {
                                    "web": f"https://freelancehunt.com/project/test/{len(calls)}.html"
                                }
                            },
                        }
                    ],
                    "links": {"next": "https://api.freelancehunt.com/v2/projects?page[number]=2"},
                }
                return json.dumps(body).encode(), 200, url

        @contextmanager
        def pool(**options):
            def collect(jobs):
                for job in jobs:
                    time.sleep(0.005)
                    if job is not None:
                        yield {"job": job, "failure": {"reason": "watch_stopped"}}

            yield collect

        def immediate_failure(error, folder, attempts=1):
            value = failure_info(error, folder, attempts)
            if value["reason"] == "watch_network":
                value["retry_after"] = 0
            return value

        for fail_once in (False, True):
            opened.clear()
            closed.clear()
            calls.clear()
            with self.subTest(network_failure=fail_once), tempfile.TemporaryDirectory() as tmp:
                with (
                    patch("fl_parsing.freelancehunt.watch.PoliteTransport", Source),
                    patch("fl_parsing.freelancehunt.watch.shot_pool", side_effect=pool),
                    patch("fl_parsing.freelancehunt.watch.telemetry.reporter", return_value=None),
                    patch(
                        "fl_parsing.freelancehunt.watch.failure_info", side_effect=immediate_failure
                    ),
                ):
                    run(
                        folder=Path(tmp) / "watch",
                        database=Path(tmp) / "db.sqlite",
                        workers=1,
                        stop_requested=lambda: len(calls) >= (3 if fail_once else 2),
                    )
            self.assertEqual(len(calls), 3 if fail_once else 2)
            self.assertEqual(opened, [calls[0][0]] * (2 if fail_once else 1))
            self.assertEqual(closed, opened)
            self.assertTrue(all(item[0] == calls[0][0] for item in calls))
            self.assertNotEqual(calls[0][0], threading.get_ident())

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
                patch("fl_parsing.freelancehunt.watch.PoliteTransport", Source),
                patch(
                    "fl_parsing.freelancehunt.watch.telemetry.reporter", return_value=Publisher()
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

    def test_solver_uses_only_fh_target_domains_on_existing_media_capable_lease(self):
        class Solver:
            domains = ("freelancehunt.com",)

        class Resource:
            remaining_seconds = 100
            challenge_status = {"attempted": False, "solver_ready": False}

            def __init__(self, resource, **options):
                self.adapter = options["adapter"]

            def __enter__(self):
                self.adapter.capture = (b"accepted", 200, self.adapter.target_url, {})
                return self

            def __exit__(self, *args):
                pass

        transport = PoliteTransport(("freelancehunt.com", "youtube.com"), None, solver=Solver())
        transport.route = {"lease_id": "same-owned-lease"}
        transport.http, transport.deadline = object(), time.monotonic() + 900
        url = "https://freelancehunt.com/project/test/1.html"
        with patch("session_provider.ResourceSession", side_effect=Resource) as resource:
            self.assertEqual(transport._solve(url), (b"accepted", 200, url))
        self.assertEqual(resource.call_args.args, ("freelancehunt.com",))
        options = resource.call_args.kwargs
        self.assertEqual(options["adapter"].domains, ("freelancehunt.com", "api.ipify.org"))
        self.assertEqual(options["adapter"].target_url, url)
        self.assertIs(
            options["adapter"].managed_options(transport.http)["solver"], transport.solver
        )
        self.assertIs(options["route"], transport.route)
        self.assertIs(options["context"], transport.http)
        self.assertEqual(transport.domains, ("freelancehunt.com", "youtube.com"))
        with patch("session_provider.ResourceSession", side_effect=ValueError("refused")):
            with self.assertRaises(HTTPFailure):
                transport._solve("https://freelancehunt.com/project/test/1.html")
        self.assertEqual(transport.domains, ("freelancehunt.com", "youtube.com"))
        with self.assertRaisesRegex(HTTPFailure, "watch_solver_target_not_allowed"):
            transport._solve("https://youtube.com/watch?v=test")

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

        with patch("fl_parsing.freelancehunt.shots.shot_session", side_effect=session):
            with shot_pool(workers=2, on_tick=lambda: None) as collect:
                for event in collect(jobs()):
                    finished.add(event["data"])
                    if event["data"] == "fast":
                        pending.append({"kind": "employer", "target": "child"})
        self.assertEqual(finished, {"slow", "fast", "child"})

    def test_error_releases_session_before_reusing_worker_and_preserves_status(self):
        opened, closed = [], []

        @contextmanager
        def session(**options):
            number = len(opened)
            opened.append(number)

            def collect(target, **kwargs):
                if target == "bad":
                    raise HTTPFailure("HTTP 403", status_code=403, blocked=True)
                self.assertEqual(closed, [0])
                return target

            try:
                yield collect
            finally:
                closed.append(number)

        with patch("fl_parsing.freelancehunt.shots.shot_session", side_effect=session):
            with shot_pool(
                workers=1,
                recycle_on_error=True,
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
        self.assertEqual(closed, [0, 1])

    def test_gate_spaces_requests_and_preserves_rejected_ip_across_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate = RequestGate(tmp, threading.Event(), 0.02, 0.04)
            gate.admit("one")
            start = time.monotonic()
            gate.admit("one")
            self.assertGreaterEqual(time.monotonic() - start, 0.035)
            start = time.monotonic()
            gate.admit("one", scope="api")
            self.assertGreaterEqual(time.monotonic() - start, 0.035)
            gate.reject("one", 1800)
            restored = RequestGate(tmp, threading.Event(), 0, 0)
            with self.assertRaises(RouteCoolingDown):
                restored.admit("one")

    def test_html_rejection_does_not_starve_api_but_api_keeps_its_own_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            gate = RequestGate(tmp, threading.Event(), 0, 0)
            gate.reject("same-ip", 1800)
            gate.admit("same-ip", scope="api")
            with self.assertRaises(RouteCoolingDown):
                gate.admit("same-ip")
            gate.reject("same-ip", 1800, scope="api")
            restored = RequestGate(tmp, threading.Event(), 0, 0)
            with self.assertRaises(RouteCoolingDown):
                restored.admit("same-ip", scope="api")

    def test_solver_route_failures_and_short_leases_do_not_wait_five_minutes(self):
        with tempfile.TemporaryDirectory() as tmp:
            for message, reason, delay in (
                ("Solver route network failure", "watch_network", 60),
                ("Not enough lease lifetime for solver", "watch_lease_expired", 30),
                ("Solver failed: SolverError: ERROR_PROXY_CONNECTION_FAILED", "watch_network", 60),
            ):
                failure = failure_info(
                    HTTPFailure(message, status_code=403, blocked=True, permanent=True), tmp
                )
                self.assertEqual((failure["reason"], failure["retry_after"]), (reason, delay))
                self.assertIn(
                    failure["solver_reason"],
                    ("route_network", "lease_too_short", "provider_proxy_failed"),
                )
            failure = failure_info(HTTPFailure("Solver failed: private credential"), tmp)
            self.assertIsNone(failure["solver_reason"])
            self.assertIsNone(failure["retry_after"])

    def test_pre_submit_block_does_not_mark_a_route_bad_but_http_403_still_does(self):
        rejected = []

        class Gate:
            def reject(self, *args, **kwargs):
                rejected.append((args, kwargs))

        transport = PoliteTransport(("freelancehunt.com",), Gate())
        transport.route = {"session_report": {"exit_ip": "192.0.2.1"}}
        for message, status, expected in (
            ("Solver failed: SolverAdmissionBlocked", 403, 0),
            ("Solver failed: SolverAttemptUnresolved", 403, 0),
            ("Solver failed: SolverSubmissionWindowTooShort", 403, 0),
            ("Solver route network failure", 403, 0),
            ("Solver failed: SolverError: ERROR_PROXY_CONNECTION_FAILED", 403, 0),
            ("Browser challenge", 403, 1),
            ("HTTP 403", 403, 2),
            ("HTTP 429", 429, 3),
            ("Solver failed: SolverError: ERROR_PROXY_CONNECTION_FAILED", 429, 4),
            ("Solver route network failure", 401, 5),
        ):
            with patch(
                "fl_parsing.freelancehunt.watch.HubTransport.get",
                side_effect=HTTPFailure(message, status_code=status),
            ):
                with self.assertRaises(HTTPFailure):
                    transport.get("https://freelancehunt.com/project/test/1.html")
            self.assertEqual(len(rejected), expected)

    def test_unsolvable_solver_attempt_does_not_ban_ip_but_site_rejections_still_do(self):
        rejected = []

        class Gate:
            def reject(self, *args, **kwargs):
                rejected.append((args, kwargs))

        transport = PoliteTransport(("freelancehunt.com",), Gate())
        transport.route = {"session_report": {"exit_ip": "192.0.2.1"}}
        unsolvable = "Solver failed: SolverError: ERROR_CAPTCHA_UNSOLVABLE"
        for message, status, expected in (
            (unsolvable, 403, 0),
            (unsolvable, 401, 1),
            (unsolvable, 429, 1),
            ("HTTP 403", 403, 1),
            ("Browser challenge", 403, 1),
            ("Solver failed: unknown", 403, 1),
        ):
            rejected.clear()
            error = HTTPFailure(message, status_code=status)
            with self.subTest(message=message, status=status):
                with patch("fl_parsing.freelancehunt.watch.HubTransport.get", side_effect=error):
                    with self.assertRaises(HTTPFailure) as caught:
                        transport.get("https://freelancehunt.com/project/test/1.html")
                self.assertIs(caught.exception, error)
                self.assertEqual(len(rejected), expected)
        with tempfile.TemporaryDirectory() as tmp:
            failure = failure_info(HTTPFailure(unsolvable, status_code=403), tmp)
            self.assertEqual(failure["reason"], "watch_solver_known_failure")
            self.assertEqual(failure["retry_after"], 300)
            self.assertEqual(failure["solver_reason"], "provider_unsolvable")

    def test_api_transport_ignores_html_cooldown_but_preserves_its_own_rejection(self):
        class Reply:
            headers = {}

            def __init__(self, status):
                self.status_code = status

            def iter_content(self, chunk_size):
                yield b'{"data": []}'

            def close(self):
                pass

        class HTTP:
            status = 200
            calls = 0

            def get(self, *args, **kwargs):
                self.calls += 1
                return Reply(self.status)

        with tempfile.TemporaryDirectory() as tmp:
            gate = RequestGate(tmp, threading.Event(), 0, 0)
            fingerprint = sha256(b"192.0.2.1").hexdigest()
            gate.reject(fingerprint, 1800)
            transport = PoliteTransport(parser.DOMAINS, gate)
            transport.route = {"session_report": {"exit_ip": "192.0.2.1"}}
            transport.http, transport.deadline = HTTP(), time.monotonic() + 900
            with patch.object(transport, "_open"):
                self.assertEqual(transport.get(parser.start_url())[1], 200)
                transport.http.status = 429
                with self.assertRaises(HTTPFailure):
                    transport.get(parser.start_url())
                with self.assertRaises(RouteCoolingDown):
                    transport.get(parser.start_url())
            self.assertEqual(transport.http.calls, 2)
            restored = RequestGate(tmp, threading.Event(), 0, 0)
            for scope in ("html", "api"):
                with self.assertRaises(RouteCoolingDown):
                    restored.admit(fingerprint, scope=scope)
            unknown = failure_info(HTTPFailure("Solver failed: SolverUnsettled"), tmp)
            self.assertEqual(unknown["reason"], "watch_payment_unknown")
            self.assertIsNone(unknown["retry_after"])

    def test_native_transport_admits_every_redirect_on_the_same_route(self):
        admissions = []

        class Gate:
            def admit(self, fingerprint):
                admissions.append(fingerprint)

        class Reply:
            def __init__(self, status, headers):
                self.status_code, self.headers = status, headers

            def iter_content(self, chunk_size):
                yield b"<main>Content</main>"

            def close(self):
                pass

        class HTTP:
            def get(self, url, **options):
                return replies.pop(0)

        replies = [Reply(302, {"Location": "https://freelancehunt.com/other"}), Reply(200, {})]
        transport = PoliteTransport(("freelancehunt.com",), Gate())
        transport.route = {"session_report": {"exit_ip": "192.0.2.1"}}
        transport.deadline, transport.http = time.monotonic() + 900, HTTP()
        with patch.object(transport, "_open"):
            body, status, effective = transport.get("https://freelancehunt.com/start")
        self.assertEqual(status, 200)
        self.assertEqual(len(admissions), 2)
        self.assertEqual(admissions[0], admissions[1])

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
                patch("fl_parsing.freelancehunt.watch.PoliteTransport", Source),
                patch("fl_parsing.freelancehunt.shots.shot_session", side_effect=session),
                patch(
                    "fl_parsing.freelancehunt.watch.telemetry.observe", return_value=nullcontext()
                ),
            ):
                state = run(
                    folder=folder,
                    database=database,
                    workers=4,
                    pause=0,
                    per_ip_pause=0,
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
