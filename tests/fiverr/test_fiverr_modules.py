from contextlib import closing, redirect_stderr
from copy import deepcopy
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from fl_curiosity.fiverr.internals.gig_loader import _fetch_gig as load_gig, load_gig as load_file
from fl_curiosity.fiverr.internals.gig import _parse_gig as parse_gig, parse_gig as parse_file
from fl_curiosity.fiverr.db.gig_writer import _save_gig as save_gig, save_gig as save_file
from fl_curiosity.fiverr.internals.pipeline import _run_pipeline as run_pipeline
from fl_curiosity.fiverr.internals import search
from fl_curiosity.fiverr.db import observations as store
from fl_curiosity.fiverr.contracts import read_json, write_json
from fl_curiosity.tests.fiverr.test_fiverr_search import html
from fl_curiosity.tests.paths import FIVERR_FIXTURES, REPO_ROOT, STATE_TESTS

BASE = FIVERR_FIXTURES
URL = "https://www.fiverr.com/user173/do-professional-video-editing-or-whatever-you-want"
AUDIT = BASE / "gig-audits" / "20261001T091125Z-video-editor"


class ModuleTests(unittest.TestCase):
    def setUp(self):
        temporary = STATE_TESTS
        temporary.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=temporary)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "test.sqlite"
        self.body = (AUDIT / "response.sanitized.html").read_text(encoding="utf-8")
        self.cfg = {"provider": "scraperapi", "country": "us", "timeout": 10, "session_number": 1}

    def load(self, oid="acq", **kwargs):
        return load_gig(
            URL,
            self.cfg,
            credential="SECRET",
            requester=Mock(
                return_value=Mock(status_code=200, text=self.body, headers={"sa-credit-cost": "10"})
            ),
            acquisition_id=oid,
            **kwargs,
        )

    def sql(self, text):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute(text).fetchall()

    def test_loader_returns_original_payload_without_database_access(self):
        with patch("sqlite3.connect", side_effect=AssertionError("no DB in loader")):
            raw = self.load(archive=self.root / "raw")
        self.assertTrue(raw["ok"])
        self.assertEqual(raw["kind"], "fiverr.gig.raw")
        self.assertEqual(
            raw["payload"], json.loads((AUDIT / "page-data.json").read_text(encoding="utf-8"))
        )
        self.assertEqual(raw["transport"]["credits"], 10)
        self.assertEqual(read_json(self.root / "raw.json"), raw)
        self.assertFalse(self.db.exists())

    def test_parser_is_pure_and_writer_handles_relations_and_replay(self):
        raw = self.load()
        original = deepcopy(raw)
        with (
            patch("sqlite3.connect", side_effect=AssertionError("no DB in parser")),
            patch("requests.get", side_effect=AssertionError("no network")),
        ):
            parsed = parse_gig(raw)
        self.assertEqual(raw, original)
        self.assertEqual(len(parsed["tables"]["gigs"]), 1)
        self.assertEqual(
            len(
                [
                    row
                    for row in parsed["tables"]["media"]
                    if row["scope"] in ("gig_gallery", "delivered_work")
                ]
            ),
            7,
        )
        self.assertEqual(len(parsed["tables"]["media"]), 20)
        self.assertEqual(len(parsed["tables"]["reviews"]), 5)
        with patch("requests.get", side_effect=AssertionError("no network in writer")):
            saved = save_gig(parsed, self.db)
            again = save_gig(parsed, self.db)
        self.assertTrue(saved["added"])
        self.assertFalse(again["added"])
        self.assertEqual(self.sql("PRAGMA foreign_key_check"), [])
        changed = deepcopy(parsed)
        changed["tables"]["gigs"][0]["title"] = "Changed interpretation"
        with self.assertRaisesRegex(ValueError, "parsed_replay_mismatch"):
            save_gig(changed, self.db)
        self.assertEqual(
            self.sql("SELECT title FROM gigs")[0][0], raw["payload"]["general"]["gigTitle"]
        )

    def test_same_content_new_acquisition_retains_two_gigs(self):
        raw = self.load()
        save_gig(parse_gig(raw), self.db)
        raw["acquisition_id"] = "new-acquisition"
        save_gig(parse_gig(raw), self.db)
        self.assertEqual(self.sql("SELECT count(*),count(DISTINCT gig_id) FROM gigs"), [(2, 1)])

    def test_invalid_rows_roll_back_observation(self):
        parsed = parse_gig(self.load())
        parsed["tables"]["media_links"][0]["observation_id"] = "wrong"
        with self.assertRaisesRegex(ValueError, "invalid_row_contract"):
            save_gig(parsed, self.db)
        self.assertEqual(self.sql("SELECT count(*) FROM observations"), [(0,)])

    def test_failed_loader_and_version_fail_closed(self):
        raw = load_gig(
            URL,
            self.cfg,
            credential="SECRET",
            requester=Mock(
                return_value=Mock(status_code=403, text="<html>SECRET</html>", headers={})
            ),
            archive=self.root / "failed",
        )
        self.assertFalse(raw["ok"])
        self.assertEqual(raw["error"], "http_403")
        self.assertNotIn("SECRET", (self.root / "failed.html").read_text())
        with self.assertRaisesRegex(ValueError, "upstream_failed"):
            parse_gig(raw)
        raw = self.load()
        raw["schema_version"] = 999
        with self.assertRaisesRegex(ValueError, "unsupported_contract"):
            parse_gig(raw)

    def searcher(self, input_path, output_path, count=2):
        config = read_json(input_path)
        directory = Path(output_path).parent / "search"
        # A two-position search fixture joined to a real, archived gig payload.
        card = {
            "gig_id": 284708838,
            "title": "edit a video",
            "seller_name": "user173",
            "gig_url": "/user173/do-professional-video-editing-or-whatever-you-want",
        }
        page = search.parse_page(html(page=1, gigs=[card] * count), config["query"], 1)
        page["fetched_at"] = "2026-10-01T13:00:00+00:00"
        cfg = {
            "query": config["query"],
            "run_id": config["run_id"] + ":search",
            "provider": "scraperapi",
            "created_at": config["created_at"],
        }
        status = {
            "complete": True,
            "run_id": cfg["run_id"],
            "pages_collected": [1],
            "stop_reason": "user_limit",
        }
        store.persist_run(self.db, directory, cfg, {1: page}, status)
        write_json(output_path, {"results": page["gigs"], "status": status})
        return Path(output_path)

    def pipeline_config(self, limit=2):
        return {
            "run_id": "pipeline-test",
            "database": str(self.db),
            "query": "video editing",
            "created_at": "2026-10-01T13:00:00+00:00",
            "max_gigs": limit,
            "detail_provider": "scraperapi",
            "country": "us",
            "timeout": 10,
            "session_number": 1,
        }

    def loader(self, input_path, output_path):
        return load_file(
            input_path,
            output_path,
            credential="SECRET",
            requester=Mock(
                return_value=Mock(status_code=200, text=self.body, headers={"sa-credit-cost": "10"})
            ),
        )

    def test_pipeline_detail_loads_overlap_with_bounded_workers_and_serial_writes(self):
        config = {**self.pipeline_config(limit=5), "workers": 2}
        barrier = threading.Barrier(2)
        lock = threading.Lock()
        owner = threading.get_ident()
        active = peak = 0
        calls = []
        writers = []

        def loader(input_path, output_path):
            nonlocal active, peak
            index = int(Path(input_path).stem)
            with lock:
                active += 1
                peak = max(peak, active)
                calls.append(index)
            try:
                if index < 2:
                    barrier.wait(timeout=2)
                return self.loader(input_path, output_path)
            finally:
                with lock:
                    active -= 1

        def writer(*args, **kwargs):
            writers.append(threading.get_ident())
            return save_file(*args, **kwargs)

        def searcher(input_path, output_path):
            return self.searcher(input_path, output_path, count=5)

        with patch("fl_curiosity.fiverr.internals.pipeline.save_gig", side_effect=writer):
            result = run_pipeline(config, self.root / "parallel", searcher=searcher, loader=loader)
        self.assertTrue(result["complete"], result["error"])
        self.assertEqual(2, peak)
        self.assertEqual(list(range(5)), sorted(calls))
        self.assertEqual([owner] * 5, writers)
        references = read_json(self.root / "parallel/references.json")
        self.assertEqual([1, 2, 3, 4, 5], [r["position_on_page"] for r in references])
        resumed = run_pipeline(
            config,
            self.root / "parallel",
            searcher=searcher,
            loader=Mock(side_effect=AssertionError("no network on resume")),
        )
        self.assertTrue(resumed["complete"], resumed["error"])
        self.assertEqual(5, result["detail_cost"]["requests_reserved"])
        self.assertEqual(5, resumed["detail_cost"]["requests_reserved"])
        self.assertEqual(
            [(5,)], self.sql("SELECT count(*) FROM observations WHERE kind='gig_detail'")
        )
        self.assertEqual([], self.sql("PRAGMA foreign_key_check"))

    def test_pipeline_stops_admission_and_retains_inflight_raw_after_failure(self):
        config = {**self.pipeline_config(limit=5), "workers": 2}
        barrier = threading.Barrier(2)
        failed = threading.Event()
        calls = []
        lock = threading.Lock()

        def loader(input_path, output_path):
            index = int(Path(input_path).stem)
            with lock:
                calls.append(index)
            barrier.wait(timeout=2)
            if index == 0:
                failed.set()
                raise OSError("first load failed")
            self.assertTrue(failed.wait(2))
            return self.loader(input_path, output_path)

        def searcher(input_path, output_path):
            return self.searcher(input_path, output_path, count=5)

        result = run_pipeline(
            config, self.root / "failed-parallel", searcher=searcher, loader=loader
        )
        self.assertEqual("OSError", result["error"])
        self.assertEqual([0, 1], sorted(calls))
        self.assertTrue((self.root / "failed-parallel/items/000001.json").exists())
        resumed_calls = []

        def resume_loader(input_path, output_path):
            resumed_calls.append(int(Path(input_path).stem))
            return self.loader(input_path, output_path)

        resumed = run_pipeline(
            config,
            self.root / "failed-parallel",
            searcher=searcher,
            loader=resume_loader,
        )
        self.assertTrue(resumed["complete"], resumed["error"])
        self.assertEqual([0, 2, 3, 4], sorted(resumed_calls))
        self.assertEqual(5, resumed["saved_gigs"])
        self.assertEqual([], self.sql("PRAGMA foreign_key_check"))

    def test_pipeline_links_every_position_and_resumes_without_loading(self):
        loader = Mock(side_effect=self.loader)
        with redirect_stderr(io.StringIO()):
            result = run_pipeline(
                self.pipeline_config(), self.root / "run", searcher=self.searcher, loader=loader
            )
            resumed = run_pipeline(
                self.pipeline_config(),
                self.root / "run",
                searcher=self.searcher,
                loader=Mock(side_effect=AssertionError("no fetch on resume")),
            )
        self.assertTrue(result["complete"])
        self.assertTrue(resumed["complete"])
        self.assertEqual(loader.call_count, 2)
        self.assertEqual(self.sql("SELECT count(*) FROM gigs"), [(4,)])
        self.assertEqual(
            self.sql("SELECT count(*) FROM observations WHERE kind='gig_detail'"), [(2,)]
        )
        links = self.sql(
            "SELECT json_extract(context_json,'$.search_hit_row_id') FROM observations WHERE kind='gig_detail'"
        )
        self.assertEqual(len(set(links)), 2)
        with closing(sqlite3.connect(self.db)) as db:
            refs = db.execute(
                "SELECT g.* FROM gigs g JOIN observations o USING(observation_id) WHERE o.run_id=?",
                (result["collection_id"],),
            ).fetchall()
        self.assertEqual(len(refs), 2)
        self.assertEqual(self.sql("PRAGMA foreign_key_check"), [])
        self.assertEqual(result["collection_id"], resumed["collection_id"])
        self.assertEqual(result["collection_id"], "pipeline-test")
        self.assertEqual(result["schema_version"], 2)
        for key in ("results", "run_id", "source_id", "search_run_id", "database_query"):
            self.assertNotIn(key, result)

    def test_media_resolves_collection_without_leaking_other_acquisitions(self):
        from fl_curiosity.fiverr.internals.media import download_file

        with redirect_stderr(io.StringIO()):
            result = run_pipeline(
                self.pipeline_config(),
                self.root / "run",
                searcher=self.searcher,
                loader=self.loader,
            )
        other = save_gig(parse_gig(self.load("outside-collection")), self.db)
        request = self.root / "collection.json"
        write_json(request, result)
        with patch(
            "fl_curiosity.fiverr.internals.media.download", return_value={"ok": True}
        ) as download:
            download_file(request, self.root / "media.json")
        ids = download.call_args.args[1]
        self.assertEqual(len(ids), 2)
        self.assertNotIn(other["observation_id"], ids)
        self.assertEqual(
            set(ids),
            {
                r[0]
                for r in self.sql(
                    "SELECT observation_id FROM observations WHERE run_id='pipeline-test'"
                )
            },
        )
        # Existing v1 receipts remain consumable.
        write_json(
            request,
            {
                "schema_version": 1,
                "kind": "fiverr.pipeline.result",
                "database": str(self.db),
                "results": [{"observation_id": other["observation_id"]}],
            },
        )
        with patch(
            "fl_curiosity.fiverr.internals.media.download", return_value={"ok": True}
        ) as download:
            download_file(request, self.root / "legacy-media.json")
        self.assertEqual(download.call_args.args[1], [other["observation_id"]])
        for value, error in (
            (None, "missing_collection_id"),
            ("absent", "unknown_collection_id"),
            ("pipeline-test:search", "unknown_collection_id"),
        ):
            write_json(request, {**result, "collection_id": value})
            with patch(
                "fl_curiosity.fiverr.internals.media.download",
                side_effect=AssertionError("no media request"),
            ):
                with self.assertRaisesRegex(ValueError, error):
                    download_file(request, self.root / "bad-media.json")

    def test_pipeline_reports_limit_and_stops_on_failure(self):
        with redirect_stderr(io.StringIO()):
            result = run_pipeline(
                self.pipeline_config(1),
                self.root / "limited",
                searcher=self.searcher,
                loader=self.loader,
            )
        self.assertFalse(result["complete"])
        self.assertTrue(result["selected_complete"])
        self.assertEqual(result["saved_gigs"], 1)
        cfg = {**self.pipeline_config(), "run_id": "failed"}
        failed = self.load("failed")
        failed.update(ok=False, error="http_403")
        failed_path = self.root / "failed-raw.json"
        write_json(failed_path, failed)
        loader = Mock(return_value=failed_path)
        result = run_pipeline(cfg, self.root / "failed-run", searcher=self.searcher, loader=loader)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "http_403")
        loader.assert_called_once()

    def test_cli_json_round_trip(self):
        raw = self.load()
        source = self.root / "raw.json"
        target = self.root / "parsed.json"
        write_json(source, raw)
        parsed = subprocess.run(
            [
                sys.executable,
                "-B",
                str(REPO_ROOT / "run.py"),
                "--module",
                "fl_curiosity.fiverr.internals.gig",
                "--input",
                str(source),
                "--output",
                str(target),
            ],
            capture_output=True,
            encoding="utf-8",
        )
        self.assertEqual(parsed.returncode, 0, parsed.stderr)
        actual_target = Path(parsed.stdout.strip())
        self.assertEqual(read_json(actual_target)["kind"], "fiverr.gig.parsed")
        saved = subprocess.run(
            [
                sys.executable,
                "-B",
                str(REPO_ROOT / "run.py"),
                "--module",
                "fl_curiosity.fiverr.db.gig_writer",
                "--input",
                str(actual_target),
                "--output",
                str(self.root / "saved.json"),
                "--database",
                str(self.db),
            ],
            capture_output=True,
            encoding="utf-8",
        )
        self.assertEqual(saved.returncode, 0, saved.stderr)
        self.assertTrue(read_json(Path(saved.stdout.strip()))["added"])

    def test_pipeline_counts_paid_response_before_artifact_publication(self):
        def interrupted(input_path, output_path):
            acquisition = read_json(input_path)["acquisition_id"]
            write_json(
                Path(output_path).parent / "transport" / "interrupted.json",
                {
                    "acquisition_id": acquisition,
                    "ok": True,
                    "transport": {"credits": 10, "http_status": 200},
                },
            )
            raise OSError("interrupted after receiving response")

        result = run_pipeline(
            self.pipeline_config(),
            self.root / "interrupted-run",
            searcher=self.searcher,
            loader=interrupted,
        )
        self.assertFalse(result["complete"])
        self.assertEqual(result["detail_cost"]["requests_reserved"], 1)
        self.assertEqual(result["detail_cost"]["known_credits"], 10)


class FileInterfaceTests(unittest.TestCase):
    setUp = ModuleTests.setUp
    loader = ModuleTests.loader
    load = ModuleTests.load

    def test_file_chain_and_identifying_names_and_immutable_files(self):
        request = self.root / "request.json"
        write_json(
            request, {"item": {"url": URL}, "config": self.cfg, "acquisition_id": "file-acq"}
        )
        raw_path = self.loader(request, self.root / "raw" / "output.json")
        self.assertTrue(raw_path.is_absolute())
        self.assertIn("284708838__sergeykopach__", raw_path.name)
        self.assertTrue(raw_path.name.endswith("__raw.json"))
        with patch("requests.get", side_effect=AssertionError("offline")):
            parsed_path = parse_file(raw_path, self.root / "parsed" / "output.json")
            receipt = save_file(parsed_path, self.root / "saved" / "output.json", self.db)
            same = save_file(parsed_path, self.root / "saved" / "output.json", self.db)
        self.assertEqual(receipt, same)
        self.assertTrue(parsed_path.name.endswith("__parsed.json"))
        self.assertTrue(receipt.name.endswith("__saved.json"))
        self.assertEqual(read_json(receipt)["gig_id"], "284708838")
        original = raw_path.read_bytes()
        request2 = self.root / "request2.json"
        write_json(
            request2, {"item": {"url": URL}, "config": self.cfg, "acquisition_id": "different-acq"}
        )
        second = self.loader(request2, self.root / "raw" / "output.json")
        self.assertNotEqual(raw_path, second)
        self.assertEqual(raw_path.read_bytes(), original)
        self.assertEqual(len(list((self.root / "raw").glob("*__raw.json"))), 2)

    def test_real_file_pipeline_replays_search_and_gigs_without_network(self):
        from fl_curiosity.fiverr.internals.pipeline import run_pipeline as pipeline_file
        from fl_curiosity.fiverr.contracts import save_artifact

        directory = self.root / "pipeline"
        run_id = "file-pipeline"
        card = {
            "gig_id": 284708838,
            "title": "edit a video",
            "seller_name": "user173",
            "gig_url": "/user173/do-professional-video-editing-or-whatever-you-want",
        }
        page = search.parse_page(html(page=1, gigs=[card, card]), "video editing", 1)
        page["fetched_at"] = "2026-10-01T13:00:00+00:00"
        write_json(directory / "search" / "pages" / "1.json", page)
        for index in range(2):
            raw = self.load(f"pipeline:{run_id}:{index}")
            path = save_artifact(directory / "raw" / "gig.json", raw, "raw")
            write_json(directory / "items" / f"{index:06d}.json", {"raw_file": str(path)})
        request = self.root / "pipeline-request.json"
        write_json(
            request,
            {
                "query": "video editing",
                "max_gigs": 2,
                "database": str(self.db),
                "run_id": run_id,
                "run_directory": str(directory),
            },
        )
        with (
            patch("requests.get", side_effect=AssertionError("no network")),
            redirect_stderr(io.StringIO()),
        ):
            result_path = pipeline_file(request, self.root / "pipeline-result.json")
            again = pipeline_file(request, self.root / "pipeline-result.json")
        self.assertEqual(result_path, again)
        result = read_json(result_path)
        self.assertTrue(result["complete"])
        self.assertEqual(result["saved_gigs"], 2)
        self.assertEqual(result["collection_id"], run_id)
        self.assertNotIn("results", result)
        for ref in read_json(directory / "references.json"):
            for key in ("raw_json_file", "parsed_json_file", "receipt_file"):
                self.assertTrue(Path(ref[key]).is_file())
                self.assertIn("284708838__sergeykopach__", Path(ref[key]).name)

    def test_media_accepts_receipt_file_and_returns_report_path(self):
        from fl_curiosity.fiverr.internals.media import download_file
        from fl_curiosity.fiverr.contracts import save_artifact

        raw_path = save_artifact(self.root / "raw.json", self.load(), "raw")
        parsed_path = parse_file(raw_path, self.root / "parsed.json")
        receipt = save_file(parsed_path, self.root / "saved.json", self.db)
        response = Mock(
            status_code=200, headers={"Content-Type": "image/jpeg", "Content-Length": "3"}
        )
        response.iter_content.return_value = iter([b"abc"])
        output = download_file(
            receipt,
            self.root / "media-report.json",
            max_files=1,
            requester=Mock(return_value=response),
        )
        self.assertEqual(output, self.root / "media-report.json")
        self.assertEqual(read_json(output)["kind"], "fiverr.media.result")

    def test_cli_failure_also_returns_a_file_path(self):
        bad = self.root / "bad.json"
        write_json(bad, {"schema_version": 999})
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                str(REPO_ROOT / "run.py"),
                "--module",
                "fl_curiosity.fiverr.internals.gig",
                "--input",
                str(bad),
                "--output",
                str(self.root / "error.json"),
            ],
            capture_output=True,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(read_json(Path(result.stdout.strip()))["error"], "unsupported_contract")


if __name__ == "__main__":
    unittest.main()
