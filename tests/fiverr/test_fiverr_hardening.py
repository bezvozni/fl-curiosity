from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from copy import deepcopy
from contextlib import redirect_stderr
import io
from fl_curiosity.fiverr.internals import gig_loader as loader
from fl_curiosity.fiverr.contracts import read_json, write_json, save_artifact
from fl_curiosity.fiverr.internals.search import search_file
from fl_curiosity.fiverr.internals.pipeline import run_pipeline
from fl_curiosity.tests.paths import FIVERR_FIXTURES

BASE = FIVERR_FIXTURES
URL = "https://www.fiverr.com/user173/do-professional-video-editing-or-whatever-you-want"


class HardeningTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.request = self.root / "request.json"
        self.output = self.root / "raw" / "gig.json"
        self.body = (
            BASE / "gig-audits" / "20261001T091125Z-video-editor" / "response.sanitized.html"
        ).read_text(encoding="utf-8")
        write_json(self.request, {"item": {"url": URL}, "acquisition_id": "durable-acquisition"})
        self.requester = Mock(
            return_value=Mock(status_code=200, text=self.body, headers={"sa-credit-cost": "10"})
        )

    def fetch(self):
        return loader.load_gig(
            self.request, self.output, credential="SECRET", requester=self.requester
        )

    def test_repeated_acquisition_never_repeats_network(self):
        first = self.fetch()
        second = self.fetch()
        self.assertEqual(first, second)
        self.requester.assert_called_once()

    def test_crash_after_response_before_artifact_recovers_without_repaying(self):
        with patch.object(loader, "save_artifact", side_effect=OSError("disk interrupted")):
            with self.assertRaises(OSError):
                self.fetch()
        result = self.fetch()
        self.assertTrue(read_json(result)["ok"])
        self.requester.assert_called_once()

    def test_crash_before_parse_reconstructs_received_html(self):
        with patch.object(loader, "extract_json", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.fetch()
        result = self.fetch()
        self.assertTrue(read_json(result)["ok"])
        self.requester.assert_called_once()

    def test_uncertain_request_is_not_silently_repeated(self):
        self.requester.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.fetch()
        with self.assertRaisesRegex(ValueError, "acquisition_status_unknown"):
            self.fetch()
        self.requester.assert_called_once()

    def test_acquisition_cannot_be_reused_for_another_request(self):
        self.fetch()
        request = read_json(self.request)
        request["item"]["url"] = URL.replace("user173", "another")
        write_json(self.request, request)
        with self.assertRaisesRegex(ValueError, "acquisition_request_mismatch"):
            self.fetch()
        self.requester.assert_called_once()

    def test_invalid_configs_fail_before_credentials_or_network(self):
        with (
            patch("requests.get", side_effect=AssertionError("network")),
            patch(
                "fl_curiosity.fiverr.internals.search.load_provider_credential",
                side_effect=AssertionError("key"),
            ),
        ):
            for change in (
                {"max_pages": 0},
                {"workers": True},
                {"country": "invalid"},
                {"provider": "unknown"},
                {"attempts": -1},
            ):
                write_json(
                    self.request,
                    {"query": "video", "database": str(self.root / "db.sqlite"), **change},
                )
                with self.assertRaises(ValueError):
                    search_file(self.request, self.root / "search.json")
            write_json(self.request, {"query": "video", "max_gigs": True})
            with self.assertRaises(ValueError):
                run_pipeline(self.request, self.root / "pipeline.json")
            write_json(self.request, {"item": {"url": URL}, "config": {"timeout": 0}})
            with self.assertRaisesRegex(ValueError, "invalid_timeout"):
                self.fetch()

    def test_parallel_identical_artifact_saves_and_conflict(self):
        raw = read_json(self.fetch())
        with ThreadPoolExecutor(max_workers=4) as pool:
            paths = list(
                pool.map(
                    lambda _: save_artifact(self.root / "parallel" / "gig.json", raw, "raw"),
                    range(8),
                )
            )
        self.assertEqual(len(set(paths)), 1, [str(p) for p in paths])
        changed = deepcopy(raw)
        changed["payload"]["general"]["gigTitle"] = "not the original"
        with self.assertRaisesRegex(ValueError, "different_data"):
            save_artifact(self.root / "parallel" / "gig.json", changed, "raw")
        self.assertEqual(read_json(paths[0]), raw)

    def test_media_cache_uses_verified_file_without_network(self):
        from fl_curiosity.fiverr.db import observations as store
        from fl_curiosity.fiverr.internals.media import download

        database = self.root / "media.sqlite"
        oid = store.import_audit(BASE / "gig-audits" / "20261001T091125Z-video-editor", database)
        response = Mock(
            status_code=200, headers={"Content-Type": "image/png", "Content-Length": "3"}
        )
        response.iter_content.return_value = iter([b"abc"])
        first = download(
            database, [oid], self.root / "files", max_files=1, requester=Mock(return_value=response)
        )
        second = download(
            database,
            [oid],
            self.root / "files",
            max_files=1,
            reuse_existing=True,
            requester=Mock(side_effect=AssertionError("no network")),
        )
        self.assertEqual(second["network_requests"], 0)
        self.assertEqual(second["received_bytes"], 0)
        self.assertEqual(second["events"][0]["status"], "reused_cached")
        self.assertEqual(first["events"][0]["file_sha256"], second["events"][0]["file_sha256"])

    def batch_config(self):
        return {
            "run_id": "batch-recovery",
            "created_at": "2026-10-01",
            "items": [{"url": URL}],
            "database": str(self.root / "batch.sqlite"),
            "provider": "scraperapi",
            "country": "us",
            "session_number": 1,
            "timeout": 30,
            "workers": 1,
            "attempts": 1,
            "max_requests": 1,
            "source_history": "Test recovery.",
        }

    def test_batch_recovers_missing_item_pointer_without_key_or_network(self):
        from fl_curiosity.fiverr.internals.details import collect

        config = self.batch_config()
        directory = self.root / "batch"
        with redirect_stderr(io.StringIO()):
            first = collect(
                config, directory, credential_loader=lambda c: "SECRET", requester=self.requester
            )
        (directory / "items" / "000000.json").unlink()
        with redirect_stderr(io.StringIO()):
            second = collect(
                config,
                directory,
                credential_loader=Mock(side_effect=AssertionError("no key")),
                requester=Mock(side_effect=AssertionError("no network")),
            )
        self.assertTrue(second["complete"])
        self.assertEqual(first["cost"], second["cost"])
        self.assertEqual(first["items"][0]["observation_id"], second["items"][0]["observation_id"])

    def test_explicit_batch_retry_has_separate_transport_attempt_and_correct_cost(self):
        from fl_curiosity.fiverr.internals.details import collect

        config = {**self.batch_config(), "attempts": 2, "max_requests": 2}
        requester = Mock(
            side_effect=[
                Mock(status_code=403, text="<html>blocked</html>", headers={"sa-credit-cost": "5"}),
                Mock(status_code=200, text=self.body, headers={"sa-credit-cost": "10"}),
            ]
        )
        sleeper = Mock()
        with redirect_stderr(io.StringIO()):
            result = collect(
                config,
                self.root / "batch",
                credential_loader=lambda c: "SECRET",
                requester=requester,
                sleeper=sleeper,
            )
        self.assertTrue(result["complete"])
        self.assertEqual(requester.call_count, 2)
        self.assertEqual(result["cost"]["known_credits"], 15)
        self.assertEqual(result["cost"]["requests"], 2)
        sleeper.assert_called_once_with(120)


if __name__ == "__main__":
    unittest.main()
