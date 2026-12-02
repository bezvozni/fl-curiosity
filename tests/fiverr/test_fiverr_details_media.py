from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from fl_parsing.fiverr import fiverr_details as details
from fl_parsing.fiverr import fiverr_media as media
from fl_parsing.fiverr import fiverr_observations as store
from fl_parsing.transport import HTTPFailure, HubMaintenance
from fl_parsing.tests.paths import FIVERR_FIXTURES

BASE = FIVERR_FIXTURES
AUDIT = BASE / "gig-audits" / "20261001T091125Z-video-editor"
URL = "https://www.fiverr.com/user173/do-professional-video-editing-or-whatever-you-want"


class DetailsMediaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "db.sqlite"
        self.html = (AUDIT / "response.sanitized.html").read_text(encoding="utf-8")
        self.config = {
            "run_id": "test-run",
            "created_at": "2026-10-01",
            "items": [{"url": URL}],
            "database": str(self.db),
            "provider": "scraperapi",
            "workers": 1,
            "attempts": 1,
            "max_requests": 1,
            "timeout": 30,
            "country": "us",
            "session_number": 1,
            "source_history": "Test requested list.",
        }

    def sql(self, sql):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute(sql).fetchall()

    def fetch(self, body=None):
        return Mock(status_code=200, text=body or self.html, headers={"sa-credit-cost": "10"})

    def collect(self, config=None, requester=None):
        with redirect_stderr(io.StringIO()):
            return details.collect(
                config or self.config,
                self.root / "run",
                credential_loader=lambda c: "SECRET",
                requester=requester or Mock(return_value=self.fetch()),
            )

    def test_real_html_identity_and_required_fields(self):
        payload = details.parse_detail(self.html, URL)
        self.assertEqual(payload["general"]["gigId"], 284708838)
        with self.assertRaises(ValueError):
            details.parse_detail(self.html, URL, 999)
        with self.assertRaises(ValueError):
            details.parse_detail(self.html, URL.replace("user173", "other"))
        with self.assertRaises(ValueError):
            details.parse_detail("<html>Blocked</html>", URL)

    def test_details_round_trip_and_resume_without_key_network_or_new_observation(self):
        requester = Mock(return_value=self.fetch())
        status = self.collect(requester=requester)
        self.assertTrue(status["complete"])
        self.assertEqual(status["cost"]["known_credits"], 10)
        stored = json.loads(self.sql("SELECT payload_json FROM observations")[0][0])
        self.assertEqual(stored, details.parse_detail(self.html, URL))
        with redirect_stderr(io.StringIO()):
            resumed = details.collect(
                self.config,
                self.root / "run",
                credential_loader=Mock(side_effect=AssertionError("credentials")),
                requester=Mock(side_effect=AssertionError("network")),
            )
        self.assertTrue(resumed["complete"])
        self.assertEqual(self.sql("SELECT count(*) FROM observations"), [(1,)])

    def test_two_identical_urls_are_two_acquisitions_and_budget_is_enforced(self):
        cfg = {**self.config, "items": [{"url": URL}, {"url": URL}], "max_requests": 2}
        requester = Mock(return_value=self.fetch())
        self.assertTrue(self.collect(cfg, requester)["complete"])
        self.assertEqual(requester.call_count, 2)
        self.assertEqual(self.sql("SELECT count(*) FROM gigs"), [(2,)])
        cfg = {
            **cfg,
            "run_id": "limited",
            "database": str(self.root / "limited.sqlite"),
            "max_requests": 1,
        }
        with redirect_stderr(io.StringIO()):
            result = details.collect(
                cfg,
                self.root / "limited",
                credential_loader=lambda c: "SECRET",
                requester=requester,
            )
        self.assertFalse(result["complete"])
        self.assertEqual(result["cost"]["requests"], 1)

    def test_schema_failure_saves_raw_and_adds_no_gig(self):
        result = self.collect(
            requester=Mock(return_value=self.fetch("<html>Not a gig SECRET</html>"))
        )
        self.assertFalse(result["complete"])
        raw = next((self.root / "run" / "responses").rglob("*.html")).read_text()
        self.assertNotIn("SECRET", raw)
        self.assertIn("[REDACTED]", raw)
        self.assertEqual(self.sql("SELECT count(*) FROM gigs"), [(0,)])

    def test_raw_mode_does_not_claim_parsed_gig(self):
        result = self.collect({**self.config, "raw_only": True})
        self.assertTrue(result["complete"])
        self.assertTrue(result["raw_only"])
        self.assertEqual(self.sql("SELECT count(*) FROM gigs"), [(0,)])

    def media_response(self, body=b"fake-test-image", content_type="image/png"):
        response = Mock(
            status_code=200,
            headers={"Content-Type": content_type, "Content-Length": str(len(body))},
        )
        response.iter_content.return_value = iter([body])
        return response

    def media_observation(self, links):
        with store.connection(self.db) as db, db:
            sid = store.ensure_source(db, "gig_url", URL)
            oid, _ = store.append_observation(db, sid, "gig_detail", {}, observed_at=None)
            db.execute(
                "INSERT INTO gigs VALUES(?,?,?,?,?,?,?,?)",
                ("g", oid, "1", None, URL, "t", None, "{}"),
            )
            for position, (url, scope) in enumerate(links):
                store.put_media(
                    db,
                    oid,
                    f"media[{position}]",
                    "g",
                    {},
                    {"src": url},
                    position=position,
                    scope=scope,
                )
        return oid

    def test_media_fsync_receives_full_flushed_file_before_publication_and_success_event(self):
        body = b"buffered-test-image"
        url = "https://fiverr-res.cloudinary.com/durable.png"
        oid = self.media_observation([(url, "gig_gallery")])
        output = self.root / "durable-media"
        response = self.media_response(body)
        operations = []
        original_replace = Path.replace

        def sync_file(descriptor):
            self.assertEqual(os.fstat(descriptor).st_size, len(body))
            temporary = list(output.glob(".partial-*"))
            self.assertEqual(len(temporary), 1)
            self.assertEqual(temporary[0].read_bytes(), body)
            self.assertEqual(list(output.glob("*.png")), [])
            self.assertEqual(self.sql("SELECT count(*) FROM download_events"), [(0,)])
            operations.append("fsync")
            os.fsync(descriptor)

        def publish(source, destination):
            if source.name.startswith(".partial-"):
                operations.append("replace")
                self.assertEqual(self.sql("SELECT count(*) FROM download_events"), [(0,)])
            return original_replace(source, destination)

        operating_system = Mock(wraps=os)
        operating_system.fsync.side_effect = sync_file
        with (
            patch.object(media, "os", operating_system, create=True),
            patch.object(Path, "replace", publish),
        ):
            report = media.download(
                self.db, [oid], output, workers=1, requester=Mock(return_value=response)
            )
        self.assertTrue(report["complete"])
        self.assertEqual(operations, ["fsync", "replace"])
        self.assertEqual(report["events"][0]["status"], "downloaded")
        self.assertEqual(Path(report["events"][0]["local_path"]).read_bytes(), body)
        self.assertEqual(self.sql("SELECT status FROM download_events"), [("downloaded",)])
        self.assertEqual(list(output.glob(".partial-*")), [])
        response.close.assert_called_once()

    def test_media_fsync_failure_keeps_no_published_file_or_success_event(self):
        url = "https://fiverr-res.cloudinary.com/sync-failure.png"
        oid = self.media_observation([(url, "gig_gallery")])
        output = self.root / "sync-failure"
        response = self.media_response()
        operating_system = Mock(wraps=os)
        operating_system.fsync.side_effect = OSError("injected durable flush failure")
        with patch.object(media, "os", operating_system, create=True):
            report = media.download(
                self.db, [oid], output, workers=1, requester=Mock(return_value=response)
            )
        operating_system.fsync.assert_called_once()
        self.assertFalse(report["complete"])
        event = report["events"][0]
        self.assertEqual(event["status"], "failed")
        self.assertEqual(event["error"], "OSError")
        self.assertIsNone(event["local_path"])
        self.assertIsNone(event["file_sha256"])
        self.assertEqual(
            self.sql("SELECT status,local_path FROM download_events"), [("failed", None)]
        )
        self.assertEqual(list(output.glob("*.png")), [])
        self.assertEqual(list(output.glob(".partial-*")), [])
        response.close.assert_called_once()

    def test_media_rename_failure_after_fsync_keeps_no_success_event(self):
        url = "https://fiverr-res.cloudinary.com/rename-failure.png"
        oid = self.media_observation([(url, "gig_gallery")])
        output = self.root / "rename-failure"
        response = self.media_response()
        original_replace = Path.replace
        operating_system = Mock(wraps=os)

        def fail_publication(source, destination):
            if source.name.startswith(".partial-"):
                self.assertEqual(operating_system.fsync.call_count, 1)
                raise OSError("injected publication failure")
            return original_replace(source, destination)

        with (
            patch.object(media, "os", operating_system, create=True),
            patch.object(Path, "replace", fail_publication),
        ):
            report = media.download(
                self.db, [oid], output, workers=1, requester=Mock(return_value=response)
            )
        self.assertFalse(report["complete"])
        self.assertEqual(report["events"][0]["status"], "failed")
        self.assertEqual(report["events"][0]["error"], "OSError")
        self.assertEqual(
            self.sql("SELECT status,local_path FROM download_events"), [("failed", None)]
        )
        self.assertEqual(list(output.glob("*.png")), [])
        self.assertEqual(list(output.glob(".partial-*")), [])
        response.close.assert_called_once()

    def test_media_url_subset_reaches_pending_file_after_cached_front(self):
        front = "https://fiverr-res.cloudinary.com/front.png"
        pending = "https://fiverr-res.cloudinary.com/pending.png"
        oid = self.media_observation([(front, "gig_gallery"), (pending, "gig_gallery")])
        requester = Mock(side_effect=lambda *a, **k: self.media_response())
        media.download(
            self.db,
            [oid],
            self.root / "media",
            urls=[front],
            max_files=1,
            requester=requester,
        )
        requester.reset_mock()
        report = media.download(
            self.db,
            [oid],
            self.root / "media",
            urls=(pending,),
            max_files=1,
            reuse_existing=True,
            requester=requester,
        )
        self.assertEqual(requester.call_args.args[0], pending)
        requester.assert_called_once()
        self.assertTrue(report["complete"])
        self.assertFalse(report["file_limit_reached"])
        self.assertEqual(report["selected_links"], 1)
        self.assertEqual(report["selected_unique_urls"], 1)
        self.assertEqual(report["network_requests"], 1)

    def test_media_url_subset_downloads_shared_observed_url_once(self):
        shared = "https://fiverr-res.cloudinary.com/shared.png"
        other = "https://fiverr-res.cloudinary.com/other.png"
        oid = self.media_observation(
            [(shared, "gig_gallery"), (shared, "gig_gallery"), (other, "gig_gallery")]
        )
        requester = Mock(side_effect=lambda *a, **k: self.media_response())
        report = media.download(
            self.db,
            [oid],
            self.root / "media",
            urls={shared},
            all_variants=True,
            requester=requester,
        )
        requester.assert_called_once()
        self.assertEqual(requester.call_args.args[0], shared)
        self.assertEqual(report["selected_links"], 2)
        self.assertEqual(report["processed_unique_urls"], 1)
        self.assertEqual(len(report["events"]), 2)
        self.assertEqual(
            {event["status"] for event in report["events"]}, {"downloaded", "reused_in_run"}
        )
        self.assertEqual(self.sql("SELECT count(*) FROM download_events"), [(2,)])
        self.assertEqual(self.sql("PRAGMA foreign_key_check"), [])

    def test_media_unknown_or_empty_url_subset_opens_no_network(self):
        observed = "https://fiverr-res.cloudinary.com/observed.png"
        oid = self.media_observation([(observed, "gig_gallery")])
        requester = Mock(side_effect=AssertionError("unobserved URL must not be requested"))
        for urls in (["https://fiverr-res.cloudinary.com/unknown.png"], []):
            with self.subTest(urls=urls):
                report = media.download(
                    self.db, [oid], self.root / "media", urls=urls, requester=requester
                )
                self.assertTrue(report["complete"])
                self.assertEqual(report["events"], [])
                self.assertEqual(report["network_requests"], 0)
                self.assertEqual(report["selected_links"], 0)
        requester.assert_not_called()

    def test_media_url_subset_rejects_invalid_containers_and_values(self):
        for urls in ("https://fiverr-res.cloudinary.com/a.png", {}, [""], [None], iter([])):
            with self.subTest(urls=urls), self.assertRaisesRegex(ValueError, "invalid_urls"):
                media.download(self.db, [], self.root / "media", urls=urls)

    def test_avatar_download_requires_explicit_flag_and_observed_url(self):
        gallery = "https://fiverr-res.cloudinary.com/gallery.png"
        avatar = "https://fiverr-res.cloudinary.com/avatar.png"
        oid = self.media_observation([(gallery, "gig_gallery"), (avatar, "seller_avatar")])
        with store.connection(self.db) as db:
            self.assertEqual([row[2] for row in media.select_links(db, [oid])], [gallery])
            self.assertEqual(
                [row[2] for row in media.select_links(db, [oid], include_avatars=True)],
                [gallery, avatar],
            )
        requester = Mock(side_effect=lambda *a, **k: self.media_response())
        default = media.download(
            self.db, [oid], self.root / "media", urls=[avatar], requester=requester
        )
        requester.assert_not_called()
        self.assertEqual(default["events"], [])
        explicit = media.download(
            self.db,
            [oid],
            self.root / "media",
            urls=[avatar],
            include_avatars=True,
            requester=requester,
        )
        requester.assert_called_once()
        self.assertEqual(requester.call_args.args[0], avatar)
        self.assertTrue(explicit["complete"])
        self.assertEqual(explicit["selected_links"], 1)

    def test_portfolio_namespace_downloads_and_reuses_without_gig_writes(self):
        url = "https://fiverr-res.cloudinary.com/project.png"
        with store.connection(self.db) as db, db:
            sid = store.ensure_source(
                db,
                "manual",
                "https://www.fiverr.com/seller",
                provenance_description="Observed seller portfolio used for isolated media verification.",
            )
            oid, _ = store.append_observation(db, sid, "seller_portfolio", {}, observed_at=None)
            db.execute("""CREATE TABLE portfolio_media(
                    row_id TEXT PRIMARY KEY, observation_id TEXT REFERENCES observations,
                    project_id TEXT, position INTEGER, scope TEXT, kind TEXT, raw_json TEXT)""")
            db.execute("""CREATE TABLE portfolio_media_links(
                    row_id TEXT PRIMARY KEY, observation_id TEXT REFERENCES observations,
                    media_row_id TEXT REFERENCES portfolio_media, url TEXT,
                    source_path TEXT, requires_resolution INTEGER)""")
            db.execute("""CREATE TABLE portfolio_download_events(
                    download_id TEXT PRIMARY KEY, observation_id TEXT REFERENCES observations,
                    media_link_id TEXT REFERENCES portfolio_media_links,
                    started_at TEXT, finished_at TEXT, status TEXT, http_status INTEGER,
                    content_type TEXT, byte_size INTEGER, file_sha256 TEXT,
                    local_path TEXT, error TEXT, provider TEXT)""")
            db.execute(
                "INSERT INTO portfolio_media VALUES(?,?,?,?,?,?,?)",
                ("pm", oid, "project", 0, "portfolio_gallery", "image", "{}"),
            )
            db.execute(
                "INSERT INTO portfolio_media_links VALUES(?,?,?,?,?,?)",
                ("pl", oid, "pm", url, "src", 0),
            )
            self.assertEqual(media.select_links(db, [oid]), [])
            self.assertEqual(
                [row[2] for row in media.select_links(db, [oid], namespace="portfolio")], [url]
            )
        requester = Mock(side_effect=lambda *a, **k: self.media_response())
        report = media.download(
            self.db,
            [oid],
            self.root / "portfolio",
            namespace="portfolio",
            urls=[url],
            requester=requester,
        )
        requester.assert_called_once()
        self.assertEqual(report["namespace"], "portfolio")
        self.assertTrue(report["complete"])
        self.assertEqual(Path(report["events"][0]["local_path"]).read_bytes(), b"fake-test-image")
        requester.reset_mock()
        cached = media.download(
            self.db,
            [oid],
            self.root / "portfolio",
            namespace="portfolio",
            urls=[url],
            reuse_existing=True,
            requester=requester,
        )
        requester.assert_not_called()
        self.assertEqual(cached["events"][0]["status"], "reused_cached")
        self.assertEqual(self.sql("SELECT count(*) FROM portfolio_download_events"), [(2,)])
        for table in ("gigs", "media", "media_links", "download_events"):
            self.assertEqual(self.sql(f"SELECT count(*) FROM {table}"), [(0,)])
        self.assertEqual(self.sql("PRAGMA foreign_key_check"), [])

    def test_invalid_media_namespace_is_rejected_before_io(self):
        requester = Mock(side_effect=AssertionError("network"))
        connection = Mock(side_effect=AssertionError("database"))
        path = Mock(side_effect=AssertionError("filesystem"))
        with (
            patch.object(media.store, "connection", connection),
            patch.object(media, "absolute_path", path),
        ):
            for namespace in (None, [], "unknown", "portfolio; DROP TABLE gigs"):
                with (
                    self.subTest(namespace=namespace),
                    self.assertRaisesRegex(ValueError, "invalid_media_namespace"),
                ):
                    media.download(
                        self.db,
                        [],
                        self.root / "media",
                        namespace=namespace,
                        requester=requester,
                    )
                db = Mock()
                with self.assertRaisesRegex(ValueError, "invalid_media_namespace"):
                    media.select_links(db, [], namespace=namespace)
                db.execute.assert_not_called()
        connection.assert_not_called()
        path.assert_not_called()
        requester.assert_not_called()

    def test_unknown_hub_acquisition_stops_before_requesting_remaining_media(self):
        urls = [f"https://fiverr-res.cloudinary.com/{i}.png" for i in range(3)]
        oid = self.media_observation([(url, "gig_gallery") for url in urls])
        requester = Mock(side_effect=HTTPFailure("Hub lease acquisition outcome unknown"))
        report = media.download(self.db, [oid], self.root / "media", workers=1, requester=requester)
        requester.assert_called_once()
        self.assertFalse(report["complete"])
        self.assertEqual(report["stop_reason"], "hub_acquisition_unknown")
        self.assertEqual(report["processed_unique_urls"], 1)
        self.assertEqual(report["events"][0]["error"], "hub_acquisition_unknown")
        self.assertEqual(len(report["events"]), 1)
        self.assertEqual(
            self.sql("SELECT error FROM download_events"), [("hub_acquisition_unknown",)]
        )

    def test_unknown_url_aliases_stay_quarantined_and_other_files_download(self):
        bad = "https://fiverr-res.cloudinary.com/unknown.png"
        good = "https://fiverr-res.cloudinary.com/other.png"
        oid = self.media_observation([(url, "gig_gallery") for url in (bad, bad, good)])
        failed = Mock(side_effect=HTTPFailure("Hub lease acquisition outcome unknown"))
        output = self.root / "media"
        media.download(self.db, [oid], output, urls=[bad], requester=failed)
        failed.assert_called_once()
        query = "SELECT * FROM download_events WHERE error='hub_acquisition_unknown' ORDER BY rowid"
        history = self.sql(query)
        self.assertEqual(len(history), 2)
        requester = Mock(return_value=self.media_response())
        report = media.download(self.db, [oid], output, max_files=1, requester=requester)
        self.assertEqual([call.args[0] for call in requester.call_args_list], [good])
        self.assertEqual(report["quarantined_unique_urls"], 1)
        self.assertFalse(report["complete"])
        self.assertFalse(report["file_limit_reached"])
        self.assertEqual(self.sql(query), history)

    def test_stop_file_created_by_first_fetch_leaves_remaining_media_pending(self):
        urls = [f"https://fiverr-res.cloudinary.com/{i}.png" for i in range(3)]
        oid = self.media_observation([(url, "gig_gallery") for url in urls])
        stop_file = self.root / "STOP"

        def request(url, **options):
            stop_file.touch()
            return self.media_response()

        requester = Mock(side_effect=request)
        report = media.download(
            self.db,
            [oid],
            self.root / "media",
            workers=1,
            stop_requested=stop_file.exists,
            requester=requester,
        )
        requester.assert_called_once()
        self.assertFalse(report["complete"])
        self.assertEqual(report["stop_reason"], "stop_file")
        self.assertEqual(report["processed_unique_urls"], 1)
        self.assertEqual(len(report["events"]), 1)
        self.assertEqual(report["events"][0]["status"], "downloaded")
        self.assertEqual(self.sql("SELECT status FROM download_events"), [("downloaded",)])

    def test_stop_file_drains_already_started_media(self):
        urls = [f"https://fiverr-res.cloudinary.com/{i}.png" for i in range(3)]
        oid = self.media_observation([(url, "gig_gallery") for url in urls])
        stop_file = self.root / "STOP"
        second_started = threading.Event()
        stop_created = threading.Event()
        finish_second = threading.Event()
        responses = [self.media_response(), self.media_response()]

        def request(url, **options):
            if url == urls[0]:
                self.assertTrue(second_started.wait(5))
                stop_file.touch()
                stop_created.set()
                return responses[0]
            self.assertEqual(url, urls[1])
            second_started.set()
            self.assertTrue(finish_second.wait(5))
            return responses[1]

        requester = Mock(side_effect=request)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                media.download,
                self.db,
                [oid],
                self.root / "media",
                workers=2,
                stop_requested=stop_file.exists,
                requester=requester,
            )
            try:
                self.assertTrue(stop_created.wait(5))
                self.assertFalse(future.done())
            finally:
                finish_second.set()
            report = future.result(timeout=5)
        self.assertEqual(requester.call_count, 2)
        for response in responses:
            response.close.assert_called_once()
        self.assertFalse(report["complete"])
        self.assertEqual(report["stop_reason"], "stop_file")
        self.assertEqual(report["processed_unique_urls"], 2)
        self.assertEqual(len(report["events"]), 2)
        self.assertTrue(all(event["status"] == "downloaded" for event in report["events"]))

    def test_media_stop_callback_is_validated_before_io(self):
        with (
            patch.object(media.store, "connection") as connection,
            patch.object(media, "absolute_path") as path,
        ):
            for callback in (False, "STOP", 1):
                with (
                    self.subTest(callback=callback),
                    self.assertRaisesRegex(ValueError, "invalid_stop_requested"),
                ):
                    media.download(self.db, [], self.root / "media", stop_requested=callback)
        connection.assert_not_called()
        path.assert_not_called()

    def test_unknown_hub_acquisition_drains_already_started_media(self):
        urls = [f"https://fiverr-res.cloudinary.com/{i}.png" for i in range(3)]
        oid = self.media_observation([(url, "gig_gallery") for url in urls])
        second_started = threading.Event()
        unknown_raised = threading.Event()
        finish_second = threading.Event()
        response = self.media_response()

        def request(url, **options):
            if url == urls[0]:
                self.assertTrue(second_started.wait(5))
                unknown_raised.set()
                raise HTTPFailure("Hub lease acquisition outcome unknown")
            self.assertEqual(url, urls[1])
            second_started.set()
            self.assertTrue(finish_second.wait(5))
            return response

        requester = Mock(side_effect=request)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(
                media.download,
                self.db,
                [oid],
                self.root / "media",
                workers=2,
                requester=requester,
            )
            try:
                self.assertTrue(unknown_raised.wait(5))
                self.assertFalse(future.done())
            finally:
                finish_second.set()
            report = future.result(timeout=5)
        self.assertEqual(requester.call_count, 2)
        response.close.assert_called_once()
        self.assertEqual(report["stop_reason"], "hub_acquisition_unknown")
        self.assertEqual(report["processed_unique_urls"], 2)
        self.assertEqual({event["status"] for event in report["events"]}, {"downloaded", "failed"})

    def test_media_maintenance_is_distinct_and_ordinary_failures_remain_sanitized(self):
        urls = [f"https://fiverr-res.cloudinary.com/{i}.png" for i in range(2)]
        oid = self.media_observation([(url, "gig_gallery") for url in urls])
        for error, expected in (
            (HubMaintenance(), "hub_maintenance"),
            (RuntimeError("Hub lease acquisition outcome unknown"), "RuntimeError"),
            (HTTPFailure("Hub lease acquisition outcome unknown SECRET"), "HTTPFailure"),
            (HTTPFailure("HTTP 503 SECRET"), "HTTPFailure"),
            (ValueError("SECRET"), "ValueError"),
        ):
            with self.subTest(expected=expected):
                requester = Mock(side_effect=[error, self.media_response()])
                report = media.download(
                    self.db, [oid], self.root / "media", workers=1, requester=requester
                )
                self.assertEqual(requester.call_count, 2)
                self.assertIsNone(report["stop_reason"])
                self.assertEqual(report["processed_unique_urls"], 2)
                self.assertEqual(report["events"][0]["error"], expected)
                self.assertEqual(report["events"][1]["status"], "downloaded")
                self.assertNotIn("SECRET", json.dumps(report))

    def ranged_server(self, body, *, etag='"v1"', fail_at=None, full_after=None):
        """Serve byte ranges of body; optionally time out or ignore ranges later."""
        calls = []

        class Response:
            def __init__(self, status, payload, headers):
                self.status_code, self.payload, self.headers = status, payload, headers
                self.closed = False

            def iter_content(self, size):
                return iter([self.payload])

            def close(self):
                self.closed = True

        def requester(url, **options):
            spec = options["headers"]["Range"]
            start, end = (int(part) for part in spec[len("bytes=") :].split("-"))
            calls.append((start, end))
            if fail_at is not None and len(calls) == fail_at:
                raise HTTPFailure("Response exceeded total time limit")
            headers = {"Content-Type": "video/mp4", "ETag": server["etag"]}
            if full_after is not None and len(calls) > full_after:
                return Response(200, body, {**headers, "Content-Length": str(len(body))})
            end = min(end, len(body) - 1)
            headers["Content-Range"] = f"bytes {start}-{end}/{len(body)}"
            return Response(206, body[start : end + 1], headers)

        server = {"etag": etag}
        return requester, calls, server

    def test_ranged_download_resumes_after_timeout_and_publishes_whole_file(self):
        import hashlib

        body = bytes(range(256)) * 40
        url = "https://fiverr-res.cloudinary.com/video/upload/t_fiverr_hd/big.mp4"
        oid = self.media_observation([(url, "gig_gallery")])
        output = self.root / "ranged"
        requester, calls, _ = self.ranged_server(body, fail_at=3)
        with (
            patch.object(media, "RANGE_CHUNK_BYTES", 4096),
            patch.object(media, "MIN_RANGE_CHUNK_BYTES", 1024),
        ):
            first = media.download(self.db, [oid], output, workers=1, requester=requester)
            self.assertEqual(first["events"][0]["status"], "failed")
            self.assertEqual(first["events"][0]["error"], "Response exceeded total time limit")
            partial = list(output.glob(".resume-*.part"))
            self.assertEqual(len(partial), 1)
            self.assertEqual(partial[0].read_bytes(), body[:8192])
            self.assertEqual(list(output.glob("*.mp4")), [])
            calls.clear()
            second = media.download(self.db, [oid], output, workers=1, requester=requester)
        self.assertEqual(calls[0][0], 8192)
        # The timed-out route asked for a smaller chunk next time.
        self.assertEqual(calls[0][1] - calls[0][0] + 1, 2048)
        event = second["events"][0]
        self.assertEqual(event["status"], "downloaded")
        self.assertEqual(event["byte_size"], len(body))
        self.assertEqual(event["file_sha256"], hashlib.sha256(body).hexdigest())
        self.assertEqual(Path(event["local_path"]).read_bytes(), body)
        self.assertEqual(list(output.glob(".resume-*")), [])

    def test_ranged_resume_restarts_when_server_sends_full_body_or_object_changes(self):
        body = b"0123456789" * 1000
        for case in ("full_body", "etag_changed"):
            with self.subTest(case=case):
                self.db = self.root / (case + ".sqlite")
                url = f"https://fiverr-res.cloudinary.com/video/upload/{case}.mp4"
                oid = self.media_observation([(url, "gig_gallery")])
                output = self.root / case
                requester, calls, server = self.ranged_server(body, fail_at=2)
                with (
                    patch.object(media, "RANGE_CHUNK_BYTES", 4096),
                    patch.object(media, "MIN_RANGE_CHUNK_BYTES", 4096),
                ):
                    media.download(self.db, [oid], output, workers=1, requester=requester)
                    self.assertEqual(len(list(output.glob(".resume-*.part"))), 1)
                    if case == "full_body":
                        requester, calls, server = self.ranged_server(body, full_after=0)
                    else:
                        requester, calls, server = self.ranged_server(body, etag='"v2"')
                    report = media.download(self.db, [oid], output, workers=1, requester=requester)
                event = report["events"][0]
                if case == "full_body":
                    self.assertEqual(event["status"], "downloaded")
                    self.assertEqual(Path(event["local_path"]).read_bytes(), body)
                else:
                    self.assertEqual(
                        (event["status"], event["error"]), ("failed", "range_mismatch")
                    )
                    self.assertEqual(list(output.glob("*.mp4")), [])
                self.assertEqual(list(output.glob(".resume-*")), [])

    def test_media_download_records_file_and_second_fetch_as_separate_event(self):
        oid = store.import_audit(AUDIT, self.db)
        requester = Mock(side_effect=lambda *a, **k: self.media_response())
        report = media.download(
            self.db, [oid], self.root / "media", max_files=1, requester=requester
        )
        self.assertFalse(report["complete"])
        self.assertTrue(report["file_limit_reached"])
        file = Path(report["events"][0]["local_path"])
        self.assertTrue(file.exists())
        self.assertEqual(file.read_bytes(), b"fake-test-image")
        before = self.sql("SELECT count(*) FROM download_events")[0][0]
        media.download(self.db, [oid], self.root / "media", max_files=1, requester=requester)
        self.assertEqual(self.sql("SELECT count(*) FROM download_events"), [(before * 2,)])
        self.assertEqual(requester.call_count, 2)
        self.assertEqual(self.sql("PRAGMA foreign_key_check"), [])

    def test_html_and_oversize_are_not_accepted_as_media(self):
        oid = store.import_audit(AUDIT, self.db)
        html = media.download(
            self.db,
            [oid],
            self.root / "html",
            max_files=1,
            requester=Mock(
                return_value=self.media_response(b"<html>challenge</html>", "image/png")
            ),
        )
        self.assertEqual(html["events"][0]["error"], "html_instead_of_media")
        large = media.download(
            self.db,
            [oid],
            self.root / "big",
            max_files=1,
            max_bytes=2,
            requester=Mock(return_value=self.media_response()),
        )
        self.assertEqual(large["events"][0]["error"], "byte_budget_exhausted")
        self.assertEqual(list((self.root / "big").glob(".partial-*")), [])

    def test_no_unresolved_or_unapproved_url_is_requested(self):
        with store.connection(self.db) as db, db:
            sid = store.ensure_source(db, "gig_url", URL)
            oid, _ = store.append_observation(db, sid, "gig_detail", {}, observed_at=None)
            db.execute(
                "INSERT INTO gigs VALUES(?,?,?,?,?,?,?,?)",
                ("g", oid, "1", None, URL, "t", None, "{}"),
            )
            store.put_media(db, oid, "one", "g", {}, {"src": "https://127.0.0.1/internal"})
            store.put_media(
                db, oid, "two", "g", {}, {"src": "https://fiverr-res.cloudinary.com/PLACEHOLDER/x"}
            )
        requester = Mock(side_effect=AssertionError("must not request"))
        report = media.download(self.db, [oid], self.root / "out", requester=requester)
        requester.assert_not_called()
        self.assertFalse(report["complete"])

    def test_stream_limit_counts_received_overshoot_without_saving_file(self):
        oid = store.import_audit(AUDIT, self.db)
        response = self.media_response(b"123456")
        response.headers.pop("Content-Length")
        report = media.download(
            self.db,
            [oid],
            self.root / "bounded",
            max_files=1,
            max_bytes=2,
            requester=Mock(return_value=response),
        )
        self.assertEqual(report["received_bytes"], 6)
        self.assertEqual(report["events"][0]["error"], "byte_budget_exhausted")
        self.assertIsNone(report["events"][0]["local_path"])


if __name__ == "__main__":
    unittest.main()
