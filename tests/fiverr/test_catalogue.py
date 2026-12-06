"""Catalogue traversal, durable projection and real file download without external traffic."""

import gzip
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from curl_cffi.requests.exceptions import RequestException

from fl_curiosity.parallel import execute_queue
from fl_curiosity.transport import HTTPFailure, HubMaintenance
from fl_curiosity.fiverr.internals import gig
from fl_curiosity.fiverr import parser
from fl_curiosity.fiverr.internals.catalogue import Catalogue, DIRECTORY, keep_collecting
from fl_curiosity.fiverr.internals.catalogue_transport import catalogue_transport
from fl_curiosity.fiverr.contracts import RAW, VERSION, read_json, save_artifact, write_json
from fl_curiosity.tests.paths import TMP_DIR

URL = "https://www.fiverr.com/editor/edit-video"
CDN = "https://fiverr-res.cloudinary.com/video/upload/movie.mp4"


def directory():
    return (
        '<link rel="canonical" href="https://www.fiverr.com/categories">'
        '<div class="sitemap"><h2>Fiverr Gigs ® Directory</h2>'
        '<a href="/categories/video/editing">Editing</a>'
        '<a href="/categories/video/animation">Animation</a></div>'
    ).encode()


def listing():
    return json.dumps(
        {
            "listingAttributes": {"page": 1},
            "rawListingData": {"has_more": False},
            "listings": [
                {"gigs": [{"gig_id": 1, "title": "Edit", "gig_url": URL, "seller_name": "editor"}]}
            ],
        }
    ).encode()


SELLER = "https://www.fiverr.com/editor"


def profile():
    """The seller profile every gig page leads to: its one gig and no further pages."""
    return json.dumps(
        {
            "seller": {"user": {"id": 2, "name": "editor"}, "approvedGigsCount": 1},
            "gigsData": [{"gig_id": 1, "gig_url": URL, "title": "Edit"}],
        }
    ).encode()


def seller_reviews():
    review = {"id": "r1", "gig_id": 1, "username": "buyer", "value": 5, "comment": "Good"}
    return json.dumps({"reviews": [review], "has_next": False}).encode()


def detail():
    return json.dumps(
        {
            "general": {"gigId": 1, "sellerId": 2, "gigTitle": "Edit"},
            "seller": {"user": {"id": 2, "name": "editor"}},
            "gallery": {"slides": [{"slide": {"itemScopeType": "video", "videoSrc": CDN}}]},
        }
    ).encode()


class MediaResponse:
    status_code = 200
    headers = {"Content-Type": "video/mp4", "Content-Length": "3"}

    def iter_content(self, size):
        yield b"abc"

    def close(self):
        pass


class Factory:
    def __init__(self, fail=None, resources=False, paged=False):
        self.calls = []
        self.closed = 0
        self.created = 0
        self.lock = threading.Lock()
        self.fail = fail
        self.resources = resources
        self.paged = paged

    def __call__(self):
        owner = self
        with owner.lock:
            owner.created += 1

        class Transport:
            solves = 0

            def get(self, url):
                with owner.lock:
                    owner.calls.append(url)
                if owner.fail is not None:
                    owner.fail(url)
                payload = json.loads(detail())
                extra = b""
                if owner.resources:
                    payload["portfolio"] = {"username": "editor"}
                    extra = b'<script id="layout-routes">{"portfolio_page_seller_portfolio_data":"/portfolio/api/sellers/:username/portfolio"}</script>'
                body = (
                    directory()
                    if url == DIRECTORY
                    else (
                        listing()
                        if "/categories/" in url
                        else b'<link rel="canonical" href="'
                        + URL.encode()
                        + b'"><script id="perseus-initial-props">'
                        + json.dumps(payload).encode()
                        + b"</script>"
                        + extra
                    )
                )
                if "/portfolio/api/" in url:
                    project = {
                        "id": "first",
                        "title": None,
                        "source": "EXTERNAL",
                        "description": "Observed project",
                        "items": {
                            "nodes": [
                                {
                                    "id": "video",
                                    "attachment": {"contentType": "video/mp4", "mediaUrl": CDN},
                                },
                                {"id": "missing", "attachment": None},
                            ],
                            "totalCount": 2,
                        },
                    }
                    if url.endswith("/portfolio"):
                        body = json.dumps(
                            {
                                "projects": [project, {**project, "id": "second"}],
                                "firstProject": project,
                                "totalProjects": 2,
                            }
                        ).encode()
                    else:
                        body = json.dumps({**project, "id": "second"}).encode()
                if url == SELLER:
                    body = profile()
                if "/seller_page/api/reviews" in url:
                    body = seller_reviews()
                if owner.paged and "/categories/" in url:
                    data = json.loads(listing())
                    page = int(parse_qs(urlsplit(url).query).get("page", [1])[0])
                    data["listingAttributes"]["page"] = page
                    data["rawListingData"] = {"has_more": True, "next_page_offset": -21 * page}
                    body = json.dumps(data).encode()
                return body, 200, url

            def close(self):
                with owner.lock:
                    owner.closed += 1

        return Transport()


class CatalogueTests(unittest.TestCase):
    def test_narrow_confirmed_terminal_failure_waits_and_keeps_outside_jobs_unchanged(self):
        from fl_curiosity.fiverr.internals.scope import CategoryScope

        selected = "https://www.fiverr.com/categories/video/editing?page=1"
        excluded = "https://www.fiverr.com/categories/video/animation?page=1"
        error = "Solver failed: SolverError: impulse_task_terminal_failure"
        with self.network_clock() as clock:
            catalogue = Catalogue(self.root, transport_factory=Factory(), category_urls=[selected])
            try:
                self.assertTrue(catalogue.bootstrap())
                chosen = catalogue.queue.claim(catalogue.run_id(selected), "selected")
                outside = catalogue.queue.claim(catalogue.run_id(excluded), "outside")
                for task in (chosen, outside):
                    catalogue.queue.fail(task, error, blocked=True, permanent=True)
                catalogue.scope = CategoryScope(catalogue.queue, [selected], catalogue.config["id"])
                catalogue.queue.scope = catalogue.scope
                catalogue.recover_transient_tasks()
                row = catalogue.queue.db.execute(
                    "SELECT status,attempts,error,ready_at FROM tasks WHERE id=?", (chosen["id"],)
                ).fetchone()
                self.assertEqual(tuple(row), ("pending", 1, error, clock[0] + 1800))
                self.assertEqual(
                    catalogue.queue.db.execute(
                        "SELECT status,attempts,error FROM tasks WHERE id=?", (outside["id"],)
                    ).fetchone()[:],
                    ("blocked", 1, error),
                )
                self.assertFalse(catalogue.scope.ready())

                def stop_after_wait(seconds):
                    self.assertEqual(seconds, 1800)
                    (self.root / "stop.requested").touch()
                    return False

                with (
                    patch("fl_curiosity.fiverr.internals.catalogue.execute_queue") as pages,
                    patch.object(catalogue, "wait_for_retry", side_effect=stop_after_wait),
                ):
                    result = catalogue.run(workers=1, pause=0)
                self.assertEqual(result["status"], "stopped")
                pages.assert_not_called()
                self.assertEqual(
                    catalogue.queue.db.execute(
                        "SELECT attempts,ready_at FROM tasks WHERE id=?", (chosen["id"],)
                    ).fetchone()[:],
                    (1, row[3]),
                )
            finally:
                catalogue.close()

    def test_scoped_known_outcomes_retry_with_backoff_and_outside_stays_blocked(self):
        from fl_curiosity.fiverr.internals.scope import CategoryScope

        selected = "https://www.fiverr.com/categories/video/editing?page=1"
        excluded = "https://www.fiverr.com/categories/video/animation?page=1"
        for index, (error, base) in enumerate(
            (("Not enough lease lifetime for solver", 60), ("Browser challenge", 1800))
        ):
            with self.subTest(error=error), self.network_clock() as clock:
                root = self.root / ("known-" + str(index))
                catalogue = Catalogue(root, transport_factory=Factory(), category_urls=[selected])
                try:
                    self.assertTrue(catalogue.bootstrap())
                    chosen = catalogue.queue.claim(catalogue.run_id(selected), "selected")
                    outside = catalogue.queue.claim(catalogue.run_id(excluded), "outside")
                    for task in (chosen, outside):
                        catalogue.queue.fail(task, error, blocked=True, permanent=True)
                    catalogue.scope = CategoryScope(
                        catalogue.queue, [selected], catalogue.config["id"]
                    )
                    catalogue.queue.scope = catalogue.scope
                    catalogue.recover_transient_tasks()
                    row = catalogue.queue.db.execute(
                        "SELECT status,attempts,error,ready_at FROM tasks WHERE id=?",
                        (chosen["id"],),
                    ).fetchone()
                    self.assertEqual(tuple(row), ("pending", 1, error, clock[0] + base))
                    self.assertEqual(
                        catalogue.queue.db.execute(
                            "SELECT status FROM tasks WHERE id=?", (outside["id"],)
                        ).fetchone()[0],
                        "blocked",
                    )
                    with catalogue.queue.db:
                        catalogue.queue.db.execute(
                            "UPDATE tasks SET status='blocked',attempts=3 WHERE id=?",
                            (chosen["id"],),
                        )
                    catalogue.recover_transient_tasks(chosen["id"])
                    self.assertEqual(
                        catalogue.queue.db.execute(
                            "SELECT status,ready_at FROM tasks WHERE id=?", (chosen["id"],)
                        ).fetchone()[:],
                        ("pending", clock[0] + base * 4),
                    )
                finally:
                    catalogue.close()

    def test_media_leases_reuse_one_route_per_thread_and_drop_refused_routes(self):
        from fl_curiosity.fiverr.internals.catalogue_transport import MediaLeases

        created = []

        class Transport:
            def __init__(self, domains, **options):
                self.closed = 0
                self.last_headers = {"Content-Type": "image/png"}
                self.statuses = []
                created.append(self)

            def get(self, url, headers=None):
                if url.endswith("/boom"):
                    raise ConnectionError("temporary")
                status = 403 if url.endswith("/refused") else 200
                return b"png", status, url

            def close(self):
                self.closed += 1

        with patch("fl_curiosity.fiverr.internals.catalogue_transport.MediaTransport", Transport):
            leases = MediaLeases(1024)
            for name in ("a", "b", "c"):
                response = leases.get("https://fiverr-res.cloudinary.com/" + name)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.content, b"png")
            self.assertEqual(len(created), 1)
            self.assertEqual(
                leases.get("https://fiverr-res.cloudinary.com/refused").status_code, 403
            )
            self.assertEqual(created[0].closed, 1)
            leases.get("https://fiverr-res.cloudinary.com/d")
            self.assertEqual(len(created), 2)
            with self.assertRaises(ConnectionError):
                leases.get("https://fiverr-res.cloudinary.com/boom")
            self.assertEqual(created[1].closed, 1)
            thread_results = []
            worker = threading.Thread(
                target=lambda: thread_results.append(
                    leases.get("https://fiverr-res.cloudinary.com/e").status_code
                )
            )
            leases.get("https://fiverr-res.cloudinary.com/f")
            worker.start()
            worker.join()
            self.assertEqual(thread_results, [200])
            self.assertEqual(len(created), 4)
            leases.close()
            self.assertTrue(all(transport.closed == 1 for transport in created))

    def test_media_transport_skips_html_challenge_parse_for_binary_bodies(self):
        from fl_curiosity.fiverr.internals.catalogue_transport import MediaTransport

        body = b"\x00\x00\x00\x18ftypmp42<![\x10\xff\x07garbage"
        with patch("fl_curiosity.transport.classify_protection") as classify:
            for status in (200, 206):
                self.assertIsNone(
                    MediaTransport._protection(
                        body, {"content-type": "video/mp4;codecs=avc1"}, url=CDN, status=status
                    )
                )
                self.assertFalse(
                    MediaTransport._challenge(body, {"Content-Type": "image/webp"}, status=status)
                )
            classify.assert_not_called()
            classify.return_value = "challenge"
            self.assertTrue(
                MediaTransport._challenge(b"<html>", {"Content-Type": "text/html"}, url=CDN)
            )
            self.assertEqual(
                MediaTransport._protection(body, {"Content-Type": "video/mp4"}, status=403),
                "challenge",
            )
            self.assertEqual(classify.call_count, 2)

    def test_narrow_unknown_captcha_outcome_is_retried_with_growing_pause(self):
        # ADR-0007: a possibly paid unknown outcome is retried like any other failure.
        from fl_curiosity.fiverr.internals.scope import CategoryScope

        selected = "https://www.fiverr.com/categories/video/editing?page=1"
        for error in (
            "Hub lease acquisition outcome unknown",
            "Solver failed: SolverUnsettled",
            "Solver failed: SolverAttemptUnresolved",
            "Solver failed: TypeError",
        ):
            with self.subTest(error=error), self.network_clock() as clock:
                root = self.root / error.split()[-1]
                catalogue = Catalogue(root, transport_factory=Factory(), category_urls=[selected])
                try:
                    self.assertTrue(catalogue.bootstrap())
                    task = catalogue.queue.claim(catalogue.run_id(selected), "selected")
                    catalogue.queue.fail(task, error, blocked=True, permanent=True)
                    catalogue.scope = CategoryScope(
                        catalogue.queue, [selected], catalogue.config["id"]
                    )
                    catalogue.queue.scope = catalogue.scope
                    catalogue.recover_transient_tasks()
                    row = catalogue.queue.db.execute(
                        "SELECT status,attempts,error,ready_at FROM tasks WHERE id=?",
                        (task["id"],),
                    ).fetchone()
                    self.assertEqual(tuple(row), ("pending", 1, error, clock[0] + 300))
                finally:
                    catalogue.close()

    def test_resource_session_error_before_submission_is_not_a_global_stop(self):
        error = "Solver failed: ResourceSessionError before submission"
        with self.network_clock() as clock:
            catalogue = Catalogue(self.root, transport_factory=Factory())
            try:
                run = catalogue.run_id("https://www.fiverr.com/categories/video/editing?page=1")
                task = catalogue.queue.claim(run, "fixture")
                catalogue.queue.fail(task, error, blocked=True, permanent=True)
                catalogue.recover_transient_tasks(task["id"])
                self.assertEqual(
                    catalogue.queue.db.execute(
                        "SELECT status,ready_at FROM tasks WHERE id=?", (task["id"],)
                    ).fetchone()[:],
                    ("pending", clock[0] + 60),
                )
            finally:
                catalogue.close()

    def test_exact_no_submit_solver_admission_waits_without_resetting_attempt_or_body(self):
        for error, delay in (
            ("Solver failed: SolverAdmissionBlocked", 60),
            ("Solver failed: SolverSubmissionWindowTooShort", 30),
            ("Solver failed: SolverCredentialsUnavailable", 60),
        ):
            with self.subTest(error=error), self.network_clock() as clock:
                root = self.root / str(delay) / error.split()[-1]
                catalogue = Catalogue(root, transport_factory=Factory())
                try:
                    run = catalogue.run_id("https://www.fiverr.com/categories/video/editing?page=1")
                    task = catalogue.queue.claim(run, "fixture")
                    catalogue.queue.fail(
                        task,
                        error,
                        blocked=True,
                        permanent=True,
                        body=b"native challenge",
                        status_code=403,
                    )
                    catalogue.recover_transient_tasks(task["id"])
                    row = catalogue.queue.db.execute(
                        "SELECT status,attempts,error,ready_at FROM tasks WHERE id=?", (task["id"],)
                    ).fetchone()
                    self.assertEqual(tuple(row), ("pending", 1, error, clock[0] + delay))
                    self.assertEqual(
                        tuple(
                            catalogue.queue.db.execute(
                                "SELECT body,status_code FROM responses WHERE task_id=?",
                                (task["id"],),
                            ).fetchone()
                        ),
                        (b"native challenge", 403),
                    )
                finally:
                    catalogue.close()
                clock[0] += 1
                reopened = Catalogue(root, transport_factory=Factory())
                try:
                    self.assertEqual(
                        reopened.queue.db.execute(
                            "SELECT status,attempts,ready_at FROM tasks WHERE id=?", (task["id"],)
                        ).fetchone()[:],
                        ("pending", 1, row[3]),
                    )
                finally:
                    reopened.close()

    def test_unresolved_attempt_is_retained_without_retry_or_global_stop(self):
        error = "Solver failed: SolverAttemptUnresolved"
        catalogue = Catalogue(self.root, transport_factory=Factory())
        try:
            run = catalogue.run_id("https://www.fiverr.com/categories/video/editing?page=1")
            task = catalogue.queue.claim(run, "fixture")
            catalogue.queue.fail(
                task, error, blocked=True, permanent=True, body=b"native challenge", status_code=403
            )
            before = tuple(
                catalogue.queue.db.execute(
                    "SELECT * FROM tasks WHERE id=?", (task["id"],)
                ).fetchone()
            )
            response_before = tuple(
                catalogue.queue.db.execute(
                    "SELECT * FROM responses WHERE task_id=?", (task["id"],)
                ).fetchone()
            )
            self.assertEqual(catalogue.recover_transient_tasks(task["id"]), 0)
            self.assertIsNone(catalogue.queue.claim(run, "do-not-repeat"))
            self.assertEqual(
                catalogue.queue.db.execute(
                    "SELECT COUNT(*) FROM catalogue_network_retries WHERE task_id=?", (task["id"],)
                ).fetchone()[0],
                0,
            )
        finally:
            catalogue.close()
        reopened = Catalogue(self.root, transport_factory=Factory())
        try:
            self.assertEqual(
                tuple(
                    reopened.queue.db.execute(
                        "SELECT * FROM tasks WHERE id=?", (task["id"],)
                    ).fetchone()
                ),
                before,
            )
            self.assertEqual(
                tuple(
                    reopened.queue.db.execute(
                        "SELECT * FROM responses WHERE task_id=?", (task["id"],)
                    ).fetchone()
                ),
                response_before,
            )
        finally:
            reopened.close()

    def test_unresolved_attempt_allows_independent_requests_on_a_fresh_transport(self):
        selected = "https://www.fiverr.com/categories/video/editing?page=1"
        independent = "https://www.fiverr.com/categories/video/animation?page=1"
        error = "Solver failed: SolverAttemptUnresolved"

        def fail_selected(url):
            if url == selected:
                raise HTTPFailure(
                    error, blocked=True, permanent=True, body=b"native challenge", status_code=403
                )

        transports = {}

        class TrackedFactory(Factory):
            def __call__(self):
                transport = super().__call__()
                original_get = transport.get

                def get(url):
                    transports[url] = transport
                    return original_get(url)

                transport.get = get
                return transport

        factory = TrackedFactory(fail=fail_selected)
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            result = catalogue.run(
                workers=1,
                pause=0,
                batch_requests=4,
                media_requester=lambda url, **options: MediaResponse(),
            )
            self.assertEqual(result["status"], "partial")
            self.assertEqual(factory.calls.count(selected), 1)
            self.assertIn(independent, factory.calls)
            self.assertIn(URL, factory.calls)
            self.assertIsNot(transports[selected], transports[independent])
            self.assertGreaterEqual(factory.created, 2)
            self.assertEqual(factory.created, factory.closed)
            self.assertEqual(
                catalogue.queue.db.execute(
                    "SELECT status,attempts,error FROM tasks WHERE url=?", (selected,)
                ).fetchone()[:],
                ("blocked", 1, error),
            )
            self.assertEqual(
                catalogue.queue.db.execute(
                    "SELECT status FROM tasks WHERE url=?", (independent,)
                ).fetchone()[0],
                "done",
            )
        finally:
            catalogue.close()

    def test_unknown_solver_result_and_near_matching_admission_error_stay_blocked(self):
        for error in (
            "Solver failed: SolverUnsettled",
            "Solver failed: SolverAttemptUnresolved extra",
            "Solver failed: SolverAttemptUnresolved: other",
            "Solver failed: SolverAdmissionBlocked extra",
            "Solver failed: SolverCredentialsUnavailable extra",
            "Solver failed: CredentialError",
            "Solver failed: TimeoutExpired",
        ):
            with self.subTest(error=error):
                catalogue = Catalogue(
                    self.root / error.split(": ")[-1].replace(" ", "_"), transport_factory=Factory()
                )
                try:
                    run = catalogue.run_id("https://www.fiverr.com/categories/video/editing?page=1")
                    task = catalogue.queue.claim(run, "fixture")
                    catalogue.queue.fail(task, error, blocked=True, permanent=True)
                    catalogue.recover_transient_tasks(task["id"])
                    self.assertEqual(
                        catalogue.queue.db.execute(
                            "SELECT status,attempts FROM tasks WHERE id=?", (task["id"],)
                        ).fetchone()[:],
                        ("blocked", 1),
                    )
                finally:
                    catalogue.close()

    def test_narrow_category_keeps_other_roots_pending_and_only_fetches_its_media(self):
        selected = "https://www.fiverr.com/categories/video/editing?page=1"
        excluded = "https://www.fiverr.com/categories/video/animation?page=1"
        factory = Factory()
        catalogue = Catalogue(self.root, transport_factory=factory, category_urls=[selected])
        media = []
        try:
            result = catalogue.run(
                workers=1,
                pause=0,
                batch_requests=4,
                media_requester=lambda url, **options: media.append(url) or MediaResponse(),
            )
            self.assertEqual(result["status"], "frontier_exhausted")
            self.assertIn(selected, factory.calls)
            self.assertIn(URL, factory.calls)
            self.assertNotIn(excluded, factory.calls)
            self.assertEqual(media, [CDN])
            self.assertEqual(
                catalogue.queue.db.execute(
                    "SELECT status,attempts FROM tasks WHERE url=?", (excluded,)
                ).fetchone()[:],
                ("pending", 0),
            )
            self.assertFalse(catalogue.scope.pending())
        finally:
            catalogue.close()

    def test_narrow_scope_adopts_shared_pending_detail_without_broadening_shared_run(self):
        selected = "https://www.fiverr.com/categories/video/editing?page=1"
        excluded = "https://www.fiverr.com/categories/video/animation?page=1"
        outside = "https://www.fiverr.com/outsider/unrelated"
        factory = Factory()
        original = Catalogue(self.root, transport_factory=factory)
        try:
            self.assertTrue(original.bootstrap())
            run = original.run_id(excluded)
            with original.queue.db:
                original.queue.db.execute(
                    "INSERT INTO tasks(run_id,url,kind) VALUES(?,?,'detail')", (run, outside)
                )
            execute_queue(
                original.queue,
                parser,
                [run],
                workers=1,
                transport_factory=factory,
                max_requests=1,
                pause=0,
                followup_policy=original.followups,
            )
            task_id = original.queue.db.execute(
                "SELECT id FROM tasks WHERE url=?", (URL,)
            ).fetchone()[0]
        finally:
            original.close()
        resumed = Catalogue(self.root, transport_factory=factory, category_urls=[selected])
        try:
            result = resumed.run(
                workers=1,
                pause=0,
                batch_requests=4,
                media_requester=lambda *a, **k: MediaResponse(),
            )
            self.assertEqual(result["status"], "frontier_exhausted")
            self.assertEqual(factory.calls.count(URL), 1)
            self.assertNotIn(outside, factory.calls)
            self.assertEqual(
                resumed.queue.db.execute(
                    "SELECT id,status,attempts FROM tasks WHERE url=?", (URL,)
                ).fetchone()[:],
                (task_id, "done", 1),
            )
            self.assertEqual(
                resumed.queue.db.execute(
                    "SELECT status,attempts FROM tasks WHERE url=?", (outside,)
                ).fetchone()[:],
                ("pending", 0),
            )
            self.assertEqual(
                resumed.queue.db.execute(
                    "SELECT COUNT(*) FROM tasks WHERE url=?", (URL,)
                ).fetchone()[0],
                1,
            )
        finally:
            resumed.close()

    def test_scope_without_authorized_observations_does_not_download_historical_media(self):
        from types import SimpleNamespace

        catalogue = Catalogue(self.root, transport_factory=Factory())
        try:
            self.assertTrue(catalogue.bootstrap())
            execute_queue(
                catalogue.queue,
                parser,
                catalogue.eligible_runs(),
                workers=1,
                transport_factory=catalogue.transport_factory,
                max_requests=3,
                pause=0,
                followup_policy=catalogue.followups,
            )
            catalogue.project_details()
            self.assertTrue(catalogue.media_candidates(1))
            catalogue.scope = SimpleNamespace(observation_ids=lambda: [])
            with patch("fl_curiosity.fiverr.internals.catalogue.hub_get") as getter:
                self.assertIsNone(catalogue.download_media())
            getter.assert_not_called()
        finally:
            catalogue.close()

    def test_one_deferred_media_does_not_starve_page_queue_or_expired_claim(self):
        for deferred_namespace in ("gig", "portfolio"):
            with self.subTest(namespace=deferred_namespace):
                root = self.root / deferred_namespace
                catalogue = Catalogue(root, transport_factory=Factory())
                waits = []
                executions = []
                try:
                    self.assertTrue(catalogue.bootstrap())
                    run = catalogue.eligible_runs()[0]
                    original = catalogue.queue.claim(run, "old-owner")

                    def media(**options):
                        if options.get("namespace", "gig") != deferred_namespace:
                            return None
                        return {
                            "events": [{"status": "downloaded", "error": None}] * 31
                            + [{"status": "failed", "error": "hub_maintenance"}]
                        }

                    def wait(stop):
                        waits.append(1)
                        if len(waits) == 3:
                            (root / "stop.requested").touch()
                        return not catalogue.stopped()

                    def pages(*args, **options):
                        executions.append(1)
                        options.update(workers=1, max_requests=1)
                        result = execute_queue(*args, **options)
                        (root / "stop.requested").touch()
                        return result

                    with (
                        patch.object(catalogue, "download_media", side_effect=media),
                        patch(
                            "fl_curiosity.fiverr.internals.catalogue.wait_for_maintenance",
                            side_effect=wait,
                        ),
                        patch(
                            "fl_curiosity.fiverr.internals.catalogue.execute_queue",
                            side_effect=pages,
                        ),
                    ):
                        catalogue.run(workers=1, pause=0)
                    self.assertEqual(len(executions), 1)
                    row = catalogue.queue.db.execute(
                        "SELECT id,status,attempts FROM tasks WHERE id=?", (original["id"],)
                    ).fetchone()
                    self.assertEqual(tuple(row), (original["id"], "done", 2))
                finally:
                    catalogue.close()

    def test_restart_restores_receipt_after_database_commit_without_new_http(self):
        from fl_curiosity.fiverr.db import gig_writer

        factory = Factory()
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            actual_save = gig_writer.save_artifact

            def interrupted(output, value, stage):
                if stage == "saved":
                    raise OSError("fixture hard exit before receipt")
                return actual_save(output, value, stage)

            with patch.object(gig_writer, "save_artifact", side_effect=interrupted):
                # The interrupted receipt no longer ends the collection: the page body is
                # kept in incidents/ and the receipt is restored on the next start.
                catalogue.run(workers=1, pause=0, media_requester=lambda *a, **k: MediaResponse())
            self.assertTrue(list((self.root / "incidents").glob("*.body.gz")))
            self.assertEqual(
                catalogue.queue.db.execute("SELECT COUNT(*) FROM details.gigs").fetchone()[0], 1
            )
            self.assertEqual(list((self.root / "saved").glob("*.json")), [])
            original = catalogue.queue.db.execute(
                "SELECT observation_id,payload_sha256 FROM details.observations"
            ).fetchall()
        finally:
            catalogue.close()
        resumed = Catalogue(self.root, transport_factory=Factory())
        try:
            resumed.recover_local_publications()
            receipt = read_json(next((self.root / "saved").glob("*.json")))
            self.assertFalse(receipt["added"])
            self.assertEqual(receipt["observation_id"], original[0][0])
            self.assertEqual(
                [
                    tuple(row)
                    for row in resumed.queue.db.execute(
                        "SELECT observation_id,payload_sha256 FROM details.observations"
                    )
                ],
                [tuple(row) for row in original],
            )
            self.assertEqual(resumed.transport_factory.calls, [])
        finally:
            resumed.close()

    def test_startup_removes_only_its_interrupted_partial_files(self):
        catalogue = Catalogue(self.root, transport_factory=Factory())
        try:
            files = self.root / "files"
            files.mkdir()
            own = files / (".partial-" + "a" * 32)
            other = files / ".partial-user-note"
            final = files / "historical.mp4"
            for path in (own, other, final):
                path.write_bytes(b"original")
            catalogue.recover_local_publications()
            self.assertFalse(own.exists())
            self.assertEqual(other.read_bytes(), b"original")
            self.assertEqual(final.read_bytes(), b"original")
            self.assertEqual(catalogue.transport_factory.calls, [])
        finally:
            catalogue.close()

    def test_receipt_recovery_rejects_valid_parsed_from_another_acquisition(self):
        catalogue = Catalogue(self.root, transport_factory=Factory())
        try:
            catalogue.run(workers=1, pause=0, media_requester=lambda *a, **k: MediaResponse())
            parsed = next((self.root / "parsed").glob("*.json"))
            receipt = next((self.root / "saved").glob("*.json"))
            raw = read_json(next((self.root / "raw").glob("*.json")))
            raw["acquisition_id"] = "another-acquisition"
            other_raw = save_artifact(self.root / "other/raw.json", raw, "raw")
            other_parsed = gig.parse_gig(other_raw, self.root / "other/parsed.json")
            parsed.write_bytes(Path(other_parsed).read_bytes())
            receipt.unlink()
            with self.assertRaisesRegex(ValueError, "catalogue_receipt_source_mismatch"):
                catalogue.recover_local_publications()
            self.assertEqual(
                catalogue.queue.db.execute("SELECT COUNT(*) FROM details.observations").fetchone()[
                    0
                ],
                1,
            )
            self.assertFalse(receipt.exists())
        finally:
            catalogue.close()

    def setUp(self):
        root = TMP_DIR / "catalogue-tests"
        root.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=root)
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    @contextmanager
    def network_clock(self):
        clock = [time.time()]

        def sleep(seconds):
            clock[0] += seconds

        with (
            patch(
                "fl_curiosity.fiverr.internals.catalogue.time.time", side_effect=lambda: clock[0]
            ),
            patch("fl_curiosity.fiverr.internals.catalogue.time.sleep", side_effect=sleep),
            patch(
                "fl_curiosity.fiverr.internals.catalogue.time.monotonic",
                side_effect=lambda: clock[0],
            ),
            patch(
                "fl_curiosity.fiverr.db.observations.utc",
                side_effect=lambda: datetime.fromtimestamp(clock[0], timezone.utc).isoformat(),
            ),
        ):
            yield clock

    def test_bootstrap_recovers_temporary_directory_errors_without_restart(self):
        attempts = []

        def fail(url):
            if url == DIRECTORY:
                attempts.append(url)
                if len(attempts) < 3:
                    raise TimeoutError("temporary target GET failure")

        with self.network_clock():
            catalogue = Catalogue(self.root, transport_factory=Factory(fail))
            try:
                result = catalogue.run(
                    workers=1, pause=0, media_requester=lambda *a, **k: MediaResponse()
                )
                self.assertEqual(result["status"], "frontier_exhausted")
                self.assertEqual(len(attempts), 3)
                self.assertEqual(
                    catalogue.queue.db.execute(
                        "SELECT attempts FROM tasks WHERE url=?", (DIRECTORY,)
                    ).fetchone()[0],
                    3,
                )
            finally:
                catalogue.close()

    def test_media_temporary_errors_survive_more_than_three_failures(self):
        attempts = []

        def requester(url, **options):
            attempts.append(url)
            if len(attempts) <= 4:
                raise ConnectionError("temporary media GET failure")
            return MediaResponse()

        with self.network_clock():
            catalogue = Catalogue(self.root, transport_factory=Factory())
            try:
                result = catalogue.run(workers=1, pause=0, media_requester=requester)
                self.assertEqual(result["media_files"], 1)
                self.assertEqual(len(attempts), 5)
                self.assertEqual(result["status"], "frontier_exhausted")
            finally:
                catalogue.close()

    def test_unknown_outcome_is_recorded_and_does_not_prevent_other_requests(self):
        factory = Factory()
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            run = catalogue.run_id("https://www.fiverr.com/categories/video/editing?page=1")
            task = catalogue.queue.claim(run, "fixture")
            catalogue.queue.fail(
                task, "Hub lease acquisition outcome unknown", blocked=True, permanent=True
            )
            with patch.object(catalogue, "wait_for_retry", return_value=False):
                catalogue.run(
                    workers=1, pause=0, media_requester=lambda url, **options: MediaResponse()
                )
            self.assertIn(DIRECTORY, factory.calls)
            self.assertNotIn(
                "https://www.fiverr.com/categories/video/editing?page=1", factory.calls
            )
            record = read_json(self.root / "incidents" / f"{task['id']}-1.json")
            self.assertEqual(record["task"]["status"], "blocked")
            self.assertIsNone(record["response"])
        finally:
            catalogue.close()

    def test_future_crashed_claim_waits_instead_of_busy_spinning(self):
        factory = Factory()
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            self.assertTrue(catalogue.bootstrap())
            for run in catalogue.eligible_runs():
                catalogue.queue.claim(run, "crashed-fixture")
            calls = []

            def empty_batch(*args, **options):
                calls.append(1)
                if len(calls) > 1:
                    raise AssertionError("empty batch was retried without waiting")
                return {"requests_this_invocation": 0}

            def wait(seconds):
                (self.root / "stop.requested").touch()
                return False

            with (
                patch(
                    "fl_curiosity.fiverr.internals.catalogue.execute_queue", side_effect=empty_batch
                ),
                patch.object(catalogue, "wait_for_retry", side_effect=wait, create=True) as waiting,
            ):
                result = catalogue.run(workers=1, pause=0)
            self.assertEqual(result["status"], "stopped")
            waiting.assert_called_once()
            self.assertEqual(len(calls), 1)
            self.assertEqual(factory.calls, [DIRECTORY])
        finally:
            catalogue.close()

    def test_startup_recovers_failed_get_without_changing_attempt_error_or_raw(self):
        with self.network_clock() as clock:
            catalogue = Catalogue(self.root, transport_factory=Factory())
            run = catalogue.run_id("https://www.fiverr.com/categories/video/editing?page=1")
            task = catalogue.queue.claim(run, "fixture")
            with catalogue.queue.db:
                catalogue.queue.db.execute("UPDATE tasks SET attempts=3 WHERE id=?", (task["id"],))
            catalogue.queue.fail(
                task, "HTTP 503", body=b"saved temporary response", status_code=503
            )
            catalogue.close()
            catalogue = Catalogue(self.root, transport_factory=Factory())
            try:
                row = catalogue.queue.db.execute(
                    "SELECT status,attempts,error,ready_at,owner FROM tasks WHERE id=?",
                    (task["id"],),
                ).fetchone()
                self.assertEqual(tuple(row[:3]), ("pending", 3, "HTTP 503"))
                self.assertIsNone(row[4])
                self.assertEqual(row[3], clock[0] + 4)
                self.assertEqual(
                    tuple(
                        catalogue.queue.db.execute(
                            "SELECT body,status_code FROM responses WHERE task_id=?", (task["id"],)
                        ).fetchone()
                    ),
                    (b"saved temporary response", 503),
                )
                ready_at = row[3]
                clock[0] += 1
            finally:
                catalogue.close()
            catalogue = Catalogue(self.root, transport_factory=Factory())
            try:
                self.assertEqual(
                    catalogue.queue.db.execute(
                        "SELECT ready_at FROM tasks WHERE id=?", (task["id"],)
                    ).fetchone()[0],
                    ready_at,
                )
            finally:
                catalogue.close()

    def test_page_recovery_retries_only_known_transient_target_errors(self):
        for index, (error, temporary) in enumerate(
            (
                ("TimeoutError", True),
                ("ConnectionResetError", True),
                ("RequestException", True),
                ("HTTP 408", True),
                ("HTTP 429", True),
                ("HTTP 500", True),
                ("HTTP 599", True),
                ("HTTP 403", False),
                ("HTTP 404", False),
                ("fiverr_missing_field", False),
                ("Hub lease acquisition outcome unknown", False),
                ("Solver failed: SolverUnsettled", False),
                ("Solver failed: RequestException", False),
                ("Solver failed: SolverError: ERROR_ZERO_BALANCE", False),
                ("Solver failed: SolverError: impulse_task_terminal_failure", False),
                ("Solver route network failure", False),
                ("HTTPFailure", False),
                ("ValueError", False),
            )
        ):
            with self.subTest(error=error):
                catalogue = Catalogue(self.root / str(index), transport_factory=Factory())
                try:
                    run = catalogue.run_id("https://www.fiverr.com/categories/video/editing?page=1")
                    task = catalogue.queue.claim(run, "fixture")
                    catalogue.queue.fail(task, error, permanent=True)
                    catalogue.recover_transient_tasks()
                    row = catalogue.queue.db.execute(
                        "SELECT status,attempts,error FROM tasks WHERE id=?", (task["id"],)
                    ).fetchone()
                    self.assertEqual(tuple(row), ("pending" if temporary else "failed", 1, error))
                finally:
                    catalogue.close()

    def test_page_retry_backoff_is_persisted_and_capped_at_five_minutes(self):
        with self.network_clock() as clock:
            catalogue = Catalogue(self.root, transport_factory=Factory())
            try:
                run = catalogue.run_id("https://www.fiverr.com/categories/video/editing?page=1")
                task = catalogue.queue.claim(run, "fixture")
                catalogue.queue.fail(task, "ReadTimeout", permanent=True)
                for attempts, delay in ((1, 1), (2, 2), (3, 4), (10, 300)):
                    with self.subTest(attempts=attempts):
                        with catalogue.queue.db:
                            catalogue.queue.db.execute(
                                "UPDATE tasks SET status='failed',attempts=?,ready_at=0 WHERE id=?",
                                (attempts, task["id"]),
                            )
                        catalogue.recover_transient_tasks(task["id"])
                        row = catalogue.queue.db.execute(
                            "SELECT status,attempts,error,ready_at FROM tasks WHERE id=?",
                            (task["id"],),
                        ).fetchone()
                        self.assertEqual(tuple(row[:3]), ("pending", attempts, "ReadTimeout"))
                        self.assertEqual(row[3], clock[0] + delay)
                        deadline = row[3]
                        clock[0] += 0.25
                        catalogue.recover_transient_tasks(task["id"])
                        self.assertEqual(
                            catalogue.queue.db.execute(
                                "SELECT ready_at FROM tasks WHERE id=?", (task["id"],)
                            ).fetchone()[0],
                            deadline,
                        )
            finally:
                catalogue.close()

    def test_page_batch_recovers_after_more_than_three_network_errors(self):
        failures = []
        target = "https://www.fiverr.com/categories/video/editing?page=1"

        def fail(url):
            if url == target:
                failures.append(url)
                if len(failures) <= 4:
                    raise ConnectionError("temporary target GET failure")

        with self.network_clock():
            factory = Factory(fail)
            catalogue = Catalogue(self.root, transport_factory=factory)
            try:
                result = catalogue.run(
                    workers=2, pause=0, media_requester=lambda *a, **k: MediaResponse()
                )
                self.assertEqual(result["status"], "frontier_exhausted")
                self.assertEqual(len(failures), 5)
                self.assertEqual(result["saved_gigs"], 1)
                # The same pages are in the v7 database, keyed by the gig id.
                self.assertEqual(1, result["v7_pages"]["saved:gig"])
                with closing(sqlite3.connect(catalogue.v7_database)) as v7:
                    self.assertEqual(
                        1,
                        v7.execute(
                            "SELECT count(*) FROM gigs WHERE detail_observed_at IS NOT NULL"
                        ).fetchone()[0],
                    )
                self.assertEqual(factory.created, factory.closed)
                self.assertEqual(
                    catalogue.queue.db.execute(
                        "SELECT attempts FROM tasks WHERE url=?", (target,)
                    ).fetchone()[0],
                    5,
                )
            finally:
                catalogue.close()

    def test_native_request_exception_recovers_pages_and_media_after_three_failures(self):
        page_calls = []
        media_calls = []
        target = "https://www.fiverr.com/categories/video/editing?page=1"

        def fail_page(url):
            if url == target:
                page_calls.append(url)
                if len(page_calls) <= 4:
                    raise RequestException("temporary target GET failure")

        def requester(url, **options):
            media_calls.append(url)
            if len(media_calls) <= 4:
                raise RequestException("temporary media GET failure")
            return MediaResponse()

        with self.network_clock():
            catalogue = Catalogue(self.root, transport_factory=Factory(fail_page))
            try:
                result = catalogue.run(workers=1, pause=0, media_requester=requester)
                self.assertEqual(result["status"], "frontier_exhausted")
                self.assertEqual(result["saved_gigs"], 1)
                self.assertEqual(result["media_files"], 1)
                self.assertEqual(len(page_calls), 5)
                self.assertEqual(len(media_calls), 5)
            finally:
                catalogue.close()

    def test_bootstrap_retry_wait_accepts_stop_and_keeps_pending_task(self):
        def fail(url):
            raise TimeoutError("temporary target GET failure")

        factory = Factory(fail)
        catalogue = Catalogue(self.root, transport_factory=factory)

        def wait(seconds):
            (self.root / "stop.requested").touch()
            return False

        try:
            with patch.object(catalogue, "wait_for_retry", side_effect=wait):
                result = catalogue.run(workers=1, pause=0)
            self.assertEqual(result["status"], "stopped")
            self.assertEqual(factory.calls, [DIRECTORY])
            row = catalogue.queue.db.execute(
                "SELECT status,attempts,error,owner FROM tasks WHERE url=?", (DIRECTORY,)
            ).fetchone()
            self.assertEqual(tuple(row), ("pending", 1, "TimeoutError", None))
        finally:
            catalogue.close()

    def test_bootstrap_takes_a_killed_runs_directory_at_once(self):
        factory = Factory()
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            run = catalogue.run_id(DIRECTORY)
            task = catalogue.queue.claim(run, "killed-owner")
            with patch.object(catalogue, "wait_for_retry") as waiting:
                self.assertTrue(catalogue.bootstrap())
            waiting.assert_not_called()
            self.assertEqual(factory.calls, [DIRECTORY])
            row = catalogue.queue.db.execute(
                "SELECT status,owner FROM tasks WHERE id=?", (task["id"],)
            ).fetchone()
            self.assertEqual(tuple(row), ("done", None))
        finally:
            catalogue.close()

    def test_media_access_response_is_recorded_without_stopping(self):
        class Denied(MediaResponse):
            status_code = 403

        catalogue = Catalogue(self.root, transport_factory=Factory())
        try:
            with patch.object(catalogue, "wait_for_retry", return_value=False):
                catalogue.run(
                    workers=1,
                    media_workers=1,
                    pause=0,
                    media_requester=lambda *args, **options: Denied(),
                )
            self.assertFalse((self.root / "stop.requested").exists())
            saved = [read_json(path) for path in (self.root / "incidents").glob("media-*.json")]
            self.assertTrue(saved)
            self.assertEqual({item["http_status"] for item in saved}, {403})
            self.assertEqual({item["media_url"] for item in saved}, {CDN})
        finally:
            catalogue.close()

    def test_media_cooldown_survives_restart_and_waits_with_no_page_work(self):
        with self.network_clock() as clock:
            factory = Factory()
            catalogue = Catalogue(self.root, transport_factory=factory)

            def fail(url, **options):
                (self.root / "stop.requested").touch()
                raise ConnectionError("temporary media GET failure")

            try:
                self.assertEqual(
                    catalogue.run(workers=1, pause=0, media_requester=fail)["status"], "stopped"
                )
                failed_at = datetime.fromisoformat(
                    catalogue.queue.db.execute(
                        "SELECT finished_at FROM details.download_events"
                    ).fetchone()[0]
                ).timestamp()
                calls = len(factory.calls)
            finally:
                catalogue.close()
            (self.root / "stop.requested").unlink()
            clock[0] += 0.25
            catalogue = Catalogue(self.root, transport_factory=factory)
            requested_at = []

            def succeed(url, **options):
                requested_at.append(clock[0])
                return MediaResponse()

            try:
                self.assertEqual(catalogue.media_candidates(1), [])
                result = catalogue.run(workers=1, pause=0, media_requester=succeed)
                self.assertEqual(result["status"], "frontier_exhausted")
                self.assertEqual(len(requested_at), 1)
                self.assertGreaterEqual(requested_at[0], failed_at + 1)
                self.assertEqual(len(factory.calls), calls)
                self.assertEqual(result["media_files"], 1)
            finally:
                catalogue.close()

    def test_hard_media_errors_keep_three_attempt_cap(self):
        class MissingMedia(MediaResponse):
            status_code = 404

        attempts = []

        def missing(url, **options):
            attempts.append(url)
            return MissingMedia()

        catalogue = Catalogue(self.root, transport_factory=Factory())
        try:
            result = catalogue.run(workers=1, pause=0, media_requester=missing)
            self.assertEqual(len(attempts), 3)
            self.assertEqual(result["media_files"], 0)
            self.assertEqual(result["failed_media"], 1)
            catalogue.run(workers=1, pause=0, media_requester=missing)
            self.assertEqual(len(attempts), 3)
        finally:
            catalogue.close()

    def test_media_maintenance_does_not_exhaust_attempts(self):
        attempts = []

        def requester(url, **options):
            attempts.append(url)
            if len(attempts) <= 4:
                raise HubMaintenance()
            return MediaResponse()

        with self.network_clock():
            catalogue = Catalogue(self.root, transport_factory=Factory())
            try:
                result = catalogue.run(workers=1, pause=0, media_requester=requester)
                self.assertEqual(len(attempts), 5)
                self.assertEqual(result["media_files"], 1)
            finally:
                catalogue.close()

    def test_retry_wait_checks_stop_between_short_sleeps(self):
        catalogue = Catalogue(self.root, transport_factory=Factory())
        try:
            with patch(
                "fl_curiosity.fiverr.internals.catalogue.time.sleep",
                side_effect=lambda seconds: (self.root / "stop.requested").touch(),
            ) as sleeping:
                self.assertFalse(catalogue.wait_for_retry(300))
            sleeping.assert_called_once()
            self.assertLessEqual(sleeping.call_args.args[0], 0.2)
        finally:
            catalogue.close()

    def test_solver_enabled_transport_uses_gateway_client_without_local_solver(self):
        from fl_curiosity.gateway import GatewayClient

        transport = catalogue_transport(solve_challenges=True)
        self.assertTrue(transport.solve_challenges)
        self.assertIsNone(transport.solver)
        self.assertIsInstance(transport.gateway, GatewayClient)

    def test_transport_counts_captcha_solves_in_collector_folder(self):
        from fl_curiosity import captcha_ledger
        from fl_curiosity.transport import HubTransport

        transport = catalogue_transport(solve_challenges=True, ledger=self.root)

        def solved_get(this, url, *, headers=None):
            this.solves += 2
            raise RuntimeError("target failed after solving")

        with patch.object(HubTransport, "get", solved_get):
            with self.assertRaises(RuntimeError):
                transport.get("https://www.fiverr.com/categories")
        self.assertEqual(sum(captcha_ledger.read(self.root).values()), 2)
        unledgered = catalogue_transport(solve_challenges=True)
        with patch.object(HubTransport, "get", lambda this, url, *, headers=None: b"ok"):
            self.assertEqual(unledgered.get("https://www.fiverr.com/categories"), b"ok")

    def test_default_media_requester_uses_direct_route_media_transport(self):
        catalogue = Catalogue(self.root, transport_factory=Factory())
        try:
            # Media reuse one lease per thread, built in the catalogue itself.
            with patch(
                "fl_curiosity.fiverr.internals.catalogue_transport.MediaTransport"
            ) as transport_type:
                transport = transport_type.return_value
                transport.get.return_value = (b"abc", 200, CDN)
                transport.last_headers = MediaResponse.headers
                result = catalogue.run(workers=1, pause=0)
            self.assertEqual(result["media_files"], 1)
            self.assertGreater(transport_type.call_count, 0)
            for call in transport_type.call_args_list:
                self.assertNotIn("hub", call.kwargs)
            self.assertEqual(next((self.root / "files").glob("*.mp4")).read_bytes(), b"abc")
        finally:
            catalogue.close()

    def test_startup_verification_rehashes_only_changed_files_and_daily(self):
        import hashlib
        import os

        catalogue = Catalogue(self.root, transport_factory=Factory())
        try:
            catalogue.run(workers=1, pause=0, media_requester=lambda *a, **k: MediaResponse())
            file = next((self.root / "files").glob("*.mp4"))
            index = self.root / "files-verified.json"
            real = hashlib.file_digest
            calls = []

            def counting(handle, name):
                calls.append(name)
                return real(handle, name)

            def verify(now):
                calls.clear()
                with patch("fl_curiosity.fiverr.internals.catalogue.hashlib.file_digest", counting):
                    result = catalogue.verify_files(now=now)
                return result, len(calls)

            start = 1_800_000_000.0
            index.unlink(missing_ok=True)
            self.assertEqual(verify(start), (True, 1))
            self.assertTrue(index.is_file())
            # Unchanged size and mtime within a day: presence/size only.
            self.assertEqual(verify(start + 3600), (True, 0))
            # A changed mtime is re-hashed; the same bytes still pass.
            os.utime(file, ns=(file.stat().st_atime_ns, file.stat().st_mtime_ns + 10**9))
            self.assertEqual(verify(start + 7200), (True, 1))
            self.assertEqual(verify(start + 7300), (True, 0))
            # The daily full check re-hashes everything.
            self.assertEqual(verify(start + 24 * 3600 + 1), (True, 1))
            self.assertEqual(verify(start + 24 * 3600 + 2), (True, 0))
            # A corrupt index falls back to a full check.
            index.write_text("{", encoding="utf-8")
            self.assertEqual(verify(start + 24 * 3600 + 3), (True, 1))
            # Same size, different bytes and mtime: detected.
            file.write_bytes(b"xyz")
            os.utime(file, ns=(file.stat().st_atime_ns, file.stat().st_mtime_ns + 2 * 10**9))
            with self.assertRaisesRegex(ValueError, "catalogue_cache_missing_or_changed"):
                catalogue.verify_files(now=start + 24 * 3600 + 4)
            file.unlink()
            with self.assertRaisesRegex(ValueError, "catalogue_cache_missing_or_changed"):
                catalogue.verify_files(now=start + 24 * 3600 + 5)
        finally:
            catalogue.close()

    def test_category_partitions_share_details_and_download_actual_file(self):
        factory = Factory()
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            result = catalogue.run(
                workers=2, pause=0, media_requester=lambda *a, **k: MediaResponse()
            )
            self.assertEqual(result["status"], "frontier_exhausted")
            self.assertEqual(result["categories"], 2)
            self.assertEqual(result["saved_gigs"], 1)
            self.assertEqual(result["media_files"], 1)
            self.assertEqual(result["media_bytes"], 3)
            self.assertFalse(result["full_catalogue_complete"])
            self.assertFalse(result["all_reviews"])
            self.assertEqual(factory.calls.count(URL), 1)
            self.assertEqual(factory.created, factory.closed)
            self.assertEqual(next((self.root / "files").glob("*.mp4")).read_bytes(), b"abc")
            receipts = list((self.root / "saved").glob("*.json"))
            self.assertEqual(len(receipts), 1)
            self.assertTrue(read_json(receipts[0])["observation_id"].startswith(catalogue.prefix))
        finally:
            catalogue.close()

    def test_resume_keeps_directory_and_acquisition_identity_without_new_requests(self):
        factory = Factory()
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            catalogue.run(workers=2, pause=0, media_requester=lambda *a, **k: MediaResponse())
            original = list(catalogue.queue.db.execute("SELECT id,url FROM tasks"))
        finally:
            catalogue.close()
        calls = len(factory.calls)
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            result = catalogue.run(workers=2, pause=0)
            self.assertEqual(result["status"], "frontier_exhausted")
            self.assertEqual(len(factory.calls), calls)
            self.assertEqual(
                [tuple(r) for r in original],
                [tuple(r) for r in catalogue.queue.db.execute("SELECT id,url FROM tasks")],
            )
        finally:
            catalogue.close()

    def test_request_limit_is_paused_with_durable_pending_frontier(self):
        catalogue = Catalogue(self.root, transport_factory=Factory())
        try:
            result = catalogue.run(workers=1, max_requests=1, pause=0)
            self.assertEqual(result["status"], "paused")
            self.assertEqual(result["stop_reason"], "request_budget")
            self.assertGreater(result["tasks"]["pending"], 0)
        finally:
            catalogue.close()

    def test_missing_category_does_not_discard_other_partitions(self):
        def fail(url):
            if urlsplit(url).path == "/categories/video/editing":
                raise HTTPFailure("HTTP 404", status_code=404, permanent=True)

        catalogue = Catalogue(self.root, transport_factory=Factory(fail))
        try:
            result = catalogue.run(
                workers=1, pause=0, media_requester=lambda *a, **k: MediaResponse()
            )
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["saved_gigs"], 1)
            self.assertEqual(result["tasks"]["failed"], 1)
        finally:
            catalogue.close()

    def test_failed_detail_body_is_kept_only_in_its_incident(self):
        def fail(url):
            if url == URL:
                raise HTTPFailure(
                    "Browser challenge", blocked=True, body=b"challenge page", status_code=403
                )

        catalogue = Catalogue(self.root, transport_factory=Factory(fail))
        try:
            catalogue.run(workers=1, pause=0, media_requester=lambda *a, **k: MediaResponse())
            task_id, body = catalogue.queue.db.execute(
                "SELECT t.id,r.body FROM tasks t JOIN responses r ON r.task_id=t.id WHERE t.url=?",
                (URL,),
            ).fetchone()
            self.assertEqual(body, b"")
            record = read_json(self.root / "incidents" / f"{task_id}-1.json")
            kept = self.root / "incidents" / record["response"]["body_file"]
            self.assertEqual(gzip.decompress(kept.read_bytes()), b"challenge page")
        finally:
            catalogue.close()

    def test_unknown_acquisition_is_recorded_and_other_partitions_continue(self):
        def fail(url):
            if url != DIRECTORY:
                raise HTTPFailure(
                    "Hub lease acquisition outcome unknown",
                    blocked=True,
                    permanent=True,
                    body=b"gateway said nothing",
                    status_code=502,
                )

        factory = Factory(fail)
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            result = catalogue.run(workers=1, pause=0)
            self.assertEqual(result["status"], "partial")
            # Both partitions were tried once; neither unknown outcome is repeated on its own.
            self.assertEqual(len(factory.calls), 3)
            self.assertEqual(result["tasks"]["blocked"], 2)
            self.assertEqual(result["tasks"].get("pending", 0), 0)
            saved = sorted((self.root / "incidents").glob("*.json"))
            self.assertEqual(len(saved), 2)
            record = read_json(saved[0])
            self.assertEqual(record["task"]["error"], "Hub lease acquisition outcome unknown")
            self.assertEqual(record["response"]["status_code"], 502)
            body = self.root / "incidents" / record["response"]["body_file"]
            self.assertEqual(gzip.decompress(body.read_bytes()), b"gateway said nothing")
        finally:
            catalogue.close()

    def test_unavailable_detail_does_not_strand_the_other_category(self):
        def fail(url):
            if url == URL:
                raise HTTPFailure("HTTP 404", status_code=404, permanent=True)

        factory = Factory(fail)
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            result = catalogue.run(workers=1, pause=0)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["tasks"].get("pending", 0), 0)
            self.assertEqual(result["tasks"]["failed"], 1)
            self.assertEqual(len([url for url in factory.calls if "/categories/video/" in url]), 2)
        finally:
            catalogue.close()

    def test_completed_solver_failure_preserves_blocked_object_and_continues(self):
        def fail(url):
            if url == URL:
                raise HTTPFailure(
                    "Solver failed: SolverError: impulse_task_terminal_failure",
                    blocked=True,
                    permanent=True,
                )

        factory = Factory(fail)
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            result = catalogue.run(workers=1, pause=0)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["tasks"].get("pending", 0), 0)
            self.assertEqual(result["tasks"]["blocked"], 1)
            self.assertEqual(
                catalogue.queue.db.execute(
                    "SELECT error FROM tasks WHERE status='blocked'"
                ).fetchone()[0],
                "Solver failed: SolverError: impulse_task_terminal_failure",
            )
        finally:
            catalogue.close()

    def test_unknown_or_account_solver_failure_is_recorded_and_others_continue(self):
        for index, message in enumerate(
            (
                "Solver failed: SolverUnsettled",
                "Solver failed: SolverError",
                "Solver failed: SolverError: ERROR_ZERO_BALANCE",
                "Solver failed: TypeError",
            )
        ):
            with self.subTest(message=message):

                def fail(url):
                    if url != DIRECTORY:
                        raise HTTPFailure(message, blocked=True, permanent=True)

                catalogue = Catalogue(self.root / str(index), transport_factory=Factory(fail))
                try:
                    result = catalogue.run(workers=1, pause=0)
                    self.assertEqual(result["status"], "partial")
                    self.assertEqual(result["tasks"]["blocked"], 2)
                    saved = list((self.root / str(index) / "incidents").glob("*.json"))
                    self.assertEqual(len(saved), 2)
                finally:
                    catalogue.close()

    def test_unknown_media_url_is_scheduled_for_retry(self):
        # ADR-0007: an unknown lease outcome for a file is a temporary failure, not a pin.
        calls = []

        def requester(url, **options):
            calls.append(url)
            raise HTTPFailure("Hub lease acquisition outcome unknown", blocked=True, permanent=True)

        catalogue = Catalogue(self.root, transport_factory=Factory())
        try:
            with patch.object(catalogue, "wait_for_retry", return_value=False):
                result = catalogue.run(workers=1, pause=0, media_requester=requester)
            self.assertEqual(len(calls), 1)
            self.assertEqual(result["failed_media"], 1)
            self.assertIsNotNone(catalogue.media_retry_at["gig"])
            self.assertEqual(catalogue.media_candidates(1), [])
        finally:
            catalogue.close()

    def test_committed_response_projects_after_restart_without_http(self):
        factory = Factory()
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            self.assertTrue(catalogue.bootstrap())
            execute_queue(
                catalogue.queue,
                parser,
                catalogue.eligible_runs(),
                workers=2,
                transport_factory=factory,
                max_requests=5,
                phase="interleaved",
                followup_policy=catalogue.followups,
            )
        finally:
            catalogue.close()
        catalogue = Catalogue(self.root, transport_factory=lambda: self.fail("Unexpected HTTP"))
        try:
            # The gig was written while its body was in memory; the queue no longer keeps it.
            self.assertEqual(catalogue.project_details(), 0)
            parsed = read_json(next((self.root / "parsed").glob("*.json")))
            self.assertEqual(parsed["raw"]["payload"], json.loads(detail()))
            self.assertEqual(
                catalogue.queue.db.execute(
                    "SELECT r.body FROM responses r JOIN tasks t ON t.id=r.task_id "
                    "WHERE t.kind='detail'"
                ).fetchone()[0],
                b"",
            )
            gigs = sqlite3.connect(catalogue.v7_database).execute("SELECT gig_id FROM gigs")
            self.assertEqual([row[0] for row in gigs], [1])
        finally:
            catalogue.close()

    def test_stop_file_prevents_bootstrap_network(self):
        (self.root / "stop.requested").touch()
        catalogue = Catalogue(self.root, transport_factory=lambda: self.fail("Unexpected HTTP"))
        try:
            self.assertEqual(catalogue.run()["status"], "stopped")
        finally:
            catalogue.close()

    def test_full_portfolio_resources_keep_separate_media_and_do_not_inflate_gigs(self):
        factory = Factory(resources=True)
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            result = catalogue.run(
                workers=2, pause=0, media_requester=lambda *a, **k: MediaResponse()
            )
            self.assertEqual(result["status"], "frontier_exhausted")
            self.assertEqual(result["unique_gigs"], 1)
            self.assertEqual(result["saved_gigs"], 1)
            self.assertEqual(result["portfolio_projects"], 2)
            self.assertEqual(catalogue.project_resources(), 0)
            from fl_curiosity.fiverr.db import observations

            with observations.connection(catalogue.database) as db:
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM portfolio_media").fetchone()[0], 4
                )
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM portfolio_download_events").fetchone()[0], 2
                )
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
                native = json.loads(
                    db.execute("SELECT raw_json FROM portfolio_projects LIMIT 1").fetchone()[0]
                )
                self.assertIsNone(native["title"])
        finally:
            catalogue.close()

    def test_v2_portfolio_artifact_resumes_without_rewriting_its_historical_projection(self):
        payload = json.loads(detail())
        payload["portfolio"] = {
            "projectsCount": 1,
            "portfolioProjects": [{"id": "first", "item": CDN}],
        }
        raw = dict(
            schema_version=VERSION,
            kind=RAW,
            ok=True,
            acquisition_id="historic-v2",
            url=URL,
            observed_at="2026-11-23T00:00:00+00:00",
            provider="hub",
            payload=payload,
        )
        source = self.root / "request.json"
        write_json(source, raw)
        historic = gig._parse_gig(raw, parser_version=2)
        path = save_artifact(self.root / "parsed/gig.json", historic, "parsed")
        before = path.read_bytes()
        self.assertEqual(gig.parse_gig(source, self.root / "parsed/gig.json"), path)
        self.assertEqual(path.read_bytes(), before)
        fresh = gig._parse_gig(raw)
        self.assertEqual(len(fresh["tables"]["media"]), len(historic["tables"]["media"]) + 1)
        self.assertEqual(historic["parser_version"], 2)
        self.assertEqual(fresh["parser_version"], 3)

    def test_lost_manifest_cannot_relabel_saved_acquisitions(self):
        catalogue = Catalogue(self.root, transport_factory=Factory())
        catalogue.close()
        (self.root / "collection.json").unlink()
        with self.assertRaisesRegex(ValueError, "catalogue_manifest_missing"):
            Catalogue(self.root)
        self.assertFalse((self.root / "collection.json").exists())

    def test_changed_manifest_cannot_relabel_saved_acquisitions(self):
        catalogue = Catalogue(self.root)
        catalogue.close()
        manifest = read_json(self.root / "collection.json")
        manifest["id"] = "another-collection"
        write_json(self.root / "collection.json", manifest)
        with self.assertRaisesRegex(ValueError, "catalogue_manifest_identity_mismatch"):
            Catalogue(self.root)

    def test_small_batches_rotate_categories_instead_of_restarting_first_partition(self):
        factory = Factory(paged=True)
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            result = catalogue.run(workers=1, batch_requests=1, max_requests=2, pause=0)
            pages = [url for url in factory.calls if "/categories/video/" in url]
            self.assertEqual(len(pages), 2)
            self.assertEqual(
                {urlsplit(url).path for url in pages},
                {"/categories/video/editing", "/categories/video/animation"},
            )
            self.assertEqual(result["categories_started"], 2)
            self.assertEqual(read_json(self.root / "checkpoint.json")["source_cursor"], 2)
        finally:
            catalogue.close()

    def test_missing_or_changed_cached_file_blocks_resume_before_network(self):
        factory = Factory()
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            catalogue.run(workers=1, pause=0, media_requester=lambda *a, **k: MediaResponse())
            path = next((self.root / "files").glob("*.mp4"))
            calls = len(factory.calls)
            path.write_bytes(b"xyz")
            self.assertEqual(catalogue.run()["stop_reason"], "cache_missing_or_changed")
            path.unlink()
            self.assertEqual(catalogue.run()["stop_reason"], "cache_missing_or_changed")
            self.assertEqual(len(factory.calls), calls)
        finally:
            catalogue.close()

    def test_worker_failure_projects_captured_details_records_incident_and_goes_on(self):
        factory = Factory()
        catalogue = Catalogue(self.root, transport_factory=factory)
        failed = []
        waits = []

        def execute_then_fail(*args, **kwargs):
            result = execute_queue(*args, **kwargs)
            if result["details_this_invocation"] and not failed:
                failed.append(True)
                raise TimeoutError("release timed out")
            return result

        def wait(seconds):
            waits.append((seconds, read_json(self.root / "checkpoint.json")))
            return len(waits) < 2

        try:
            with (
                patch(
                    "fl_curiosity.fiverr.internals.catalogue.execute_queue",
                    side_effect=execute_then_fail,
                ),
                patch.object(catalogue, "wait_for_retry", side_effect=wait),
            ):
                catalogue.run(workers=1, pause=0, media_requester=lambda *a, **k: MediaResponse())
            seconds, checkpoint = waits[0]
            self.assertEqual(30, seconds)
            self.assertEqual(checkpoint["status"], "running")
            self.assertEqual(checkpoint["stop_reason"], "worker_error")
            self.assertEqual(checkpoint["saved_gigs"], 1)
            incident = read_json(next((self.root / "incidents").glob("worker-*.json")))
            self.assertEqual("TimeoutError", incident["error"])
            self.assertEqual(1, incident["consecutive"])
            self.assertEqual(
                catalogue.queue.db.execute(
                    "SELECT COUNT(*) FROM tasks WHERE owner IS NOT NULL"
                ).fetchone()[0],
                0,
            )
        finally:
            catalogue.close()


class KeepCollectingTests(unittest.TestCase):
    def setUp(self):
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=TMP_DIR)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_any_error_or_block_is_reported_and_restarted_in_process(self):
        write_json(self.root / "checkpoint.json", {"status": "running", "saved_gigs": 7})
        outcomes = [
            RuntimeError("Task claim changed or expired before renewal"),
            {"status": "blocked", "stop_reason": "worker_error"},
            {"status": "stopped", "stop_reason": "stop_file"},
        ]
        slept = []

        def collect_once():
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        result = keep_collecting(self.root, collect_once, ["--workers", "2"], sleep=slept.append)
        self.assertEqual("stopped", result["status"])
        self.assertEqual([], outcomes)
        reports = sorted((self.root / "incidents").glob("crash-*.json"))
        self.assertEqual(2, len(reports))
        first = read_json(reports[0])
        self.assertEqual("RuntimeError", first["error"])
        self.assertIn("renew", first["message"])
        self.assertTrue(first["traceback"])
        self.assertEqual(7, first["checkpoint"]["saved_gigs"])
        self.assertEqual(["--workers", "2"], first["argv"])
        self.assertEqual(30, first["restart_in_seconds"])
        second = read_json(reports[1])
        self.assertEqual("blocked", second["result"]["status"])
        self.assertEqual(60, second["restart_in_seconds"])
        self.assertTrue(slept)

    def test_stop_request_ends_the_restart_wait(self):
        def collect_once():
            (self.root / "stop.requested").write_text("x")
            raise OSError("disk")

        result = keep_collecting(self.root, collect_once, sleep=lambda seconds: None)
        self.assertEqual("stopped", result["status"])
        self.assertEqual([], list((self.root / "incidents").glob("crash-*.json")))


if __name__ == "__main__":
    unittest.main()
