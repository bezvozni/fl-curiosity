"""Catalogue traversal, durable projection and real file download without external traffic."""

import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from ..parallel import execute_queue
from ..transport import HTTPFailure
from . import parser
from .catalogue import Catalogue, DIRECTORY
from .fiverr_contracts import RAW, VERSION, read_json, save_artifact, write_json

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
    def setUp(self):
        root = Path(__file__).resolve().parents[1] / "state/catalogue-tests"
        root.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=root)
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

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

    def test_unknown_acquisition_stops_all_partitions_without_replay(self):
        def fail(url):
            if url != DIRECTORY:
                raise HTTPFailure(
                    "Hub lease acquisition outcome unknown", blocked=True, permanent=True
                )

        factory = Factory(fail)
        catalogue = Catalogue(self.root, transport_factory=factory)
        try:
            result = catalogue.run(workers=1, pause=0)
            self.assertEqual(result["stop_reason"], "uncertain_acquisition_or_solver")
            self.assertEqual(len(factory.calls), 2)
            self.assertEqual(result["tasks"]["pending"], 1)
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
            self.assertFalse(catalogue.global_error())
            self.assertEqual(
                catalogue.queue.db.execute(
                    "SELECT error FROM tasks WHERE status='blocked'"
                ).fetchone()[0],
                "Solver failed: SolverError: impulse_task_terminal_failure",
            )
        finally:
            catalogue.close()

    def test_unknown_or_account_solver_failure_still_stops_all_sources(self):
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
                    self.assertEqual(result["status"], "blocked")
                    self.assertEqual(result["tasks"].get("pending"), 1)
                    self.assertTrue(catalogue.global_error())
                finally:
                    catalogue.close()

    def test_unknown_media_acquisition_stops_before_retry_or_next_network_batch(self):
        calls = []

        def requester(url, **options):
            calls.append(url)
            raise HTTPFailure("Hub lease acquisition outcome unknown", blocked=True, permanent=True)

        catalogue = Catalogue(self.root, transport_factory=Factory())
        try:
            result = catalogue.run(workers=1, pause=0, media_requester=requester)
            self.assertEqual(result["status"], "blocked")
            self.assertEqual(len(calls), 1)
            result = catalogue.run(workers=1, pause=0, media_requester=requester)
            self.assertEqual(result["status"], "blocked")
            self.assertEqual(len(calls), 1)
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
            self.assertEqual(catalogue.project_details(), 1)
            self.assertEqual(catalogue.project_details(), 0)
            parsed = read_json(next((self.root / "parsed").glob("*.json")))
            self.assertEqual(parsed["raw"]["payload"], json.loads(detail()))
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
            from . import fiverr_observations as observations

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
        historic = parser._parse_gig(raw, parser_version=2)
        path = save_artifact(self.root / "parsed/gig.json", historic, "parsed")
        before = path.read_bytes()
        self.assertEqual(parser.parse_gig(source, self.root / "parsed/gig.json"), path)
        self.assertEqual(path.read_bytes(), before)
        fresh = parser._parse_gig(raw)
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

    def test_worker_cleanup_failure_projects_captured_details_and_marks_checkpoint(self):
        factory = Factory()
        catalogue = Catalogue(self.root, transport_factory=factory)

        def execute_then_fail(*args, **kwargs):
            result = execute_queue(*args, **kwargs)
            if result["details_this_invocation"]:
                raise TimeoutError("release timed out")
            return result

        try:
            with patch("fl_parsing.fiverr.catalogue.execute_queue", side_effect=execute_then_fail):
                with self.assertRaises(TimeoutError):
                    catalogue.run(workers=1, pause=0)
            checkpoint = read_json(self.root / "checkpoint.json")
            self.assertEqual(checkpoint["status"], "blocked")
            self.assertEqual(checkpoint["stop_reason"], "worker_error")
            self.assertEqual(checkpoint["saved_gigs"], 1)
            self.assertEqual(
                catalogue.queue.db.execute(
                    "SELECT COUNT(*) FROM tasks WHERE owner IS NOT NULL"
                ).fetchone()[0],
                0,
            )
        finally:
            catalogue.close()


if __name__ == "__main__":
    unittest.main()
