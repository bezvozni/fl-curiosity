import asyncio
from contextlib import closing, redirect_stderr
import io
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
from fl_curiosity.fiverr.contracts import read_json, write_json
from fl_curiosity.fiverr.internals.bulk_details import prepare, run_bulk
from fl_curiosity.tests.fiverr.test_fiverr_modules import AUDIT, URL
from fl_curiosity.tests.paths import STATE_TESTS


class BulkTests(unittest.TestCase):
    def setUp(self):
        test_root = STATE_TESTS
        test_root.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=test_root)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.body = (AUDIT / "response.sanitized.html").read_text(encoding="utf-8")
        self.active = 0
        self.peak = 0
        self.calls = 0
        self.lock = threading.Lock()

    def config(self, n=4, budget=4):
        cards = self.root / "cards.json"
        write_json(
            cards,
            {
                "collection_id": "cards-origin",
                "results": [
                    {"gig_id": 284708838 + i, "details_url": URL + str(i)} for i in range(n)
                ],
            },
        )
        return prepare(
            {
                "collection_id": "test-bulk",
                "input_cards": str(cards),
                "max_gigs": n,
                "max_requests": budget,
                "workers": 3,
                "timeout": 10,
                "database": str(self.root / "db.sqlite"),
                "source_history": "Test public gig acquisition from category cards for research",
            },
            self.root / "run",
        )

    def requester(self, url, config, credential):
        with self.lock:
            self.calls += 1
            self.active += 1
            self.peak = max(self.peak, self.active)
            overlap = getattr(self, "overlap_ready", None)
            if overlap is not None and self.active >= 2:
                overlap.set()
        try:
            if overlap is not None:
                if not overlap.wait(15):
                    raise TimeoutError("test_request_overlap_timeout")
            else:
                time.sleep(0.04)
            i = int(url[len(URL) :])
            body = self.body.replace(URL, URL + str(i)).replace("284708838", str(284708838 + i))
            return Mock(status_code=200, text=body, headers={})
        finally:
            with self.lock:
                self.active -= 1

    def run_bulk(self, config, items, **kwargs):
        with redirect_stderr(io.StringIO()):
            return asyncio.run(
                run_bulk(
                    config,
                    items,
                    self.root / "run",
                    credential_loader=Mock(return_value="TEST"),
                    **kwargs,
                )
            )

    def test_concurrent_file_chain_real_payload_provenance_and_free_resume(self):
        cfg, items = self.config()
        self.overlap_ready = threading.Event()
        result = self.run_bulk(cfg, items, requester=self.requester)
        self.assertTrue(result["complete"], result)
        self.assertEqual(self.calls, 4)
        self.assertGreater(self.peak, 1)
        self.assertLessEqual(self.peak, 3)
        refs = read_json(self.root / "run/references.json")
        for ref in refs:
            self.assertTrue(Path(ref["raw_file"]).exists())
            self.assertTrue(Path(ref["parsed_file"]).exists())
            self.assertTrue(Path(ref["receipt_file"]).exists())
        with closing(sqlite3.connect(cfg["database"])) as db:
            self.assertEqual(db.execute("select count(*) from gigs").fetchone()[0], 4)
            self.assertEqual(
                db.execute("select distinct program_key from gig_provenance").fetchall(),
                [("fiverr_bulk_details",)],
            )
            self.assertEqual(db.execute("pragma foreign_key_check").fetchall(), [])
            self.assertEqual(
                db.execute(
                    "select count(*) from record_producer_sources where program_key='fiverr_bulk_details'"
                ).fetchone()[0]
                > 4,
                True,
            )
        again = self.run_bulk(
            cfg, items, requester=Mock(side_effect=AssertionError("no paid fetch on replay"))
        )
        self.assertTrue(again["complete"])
        self.assertEqual(again["requests_reserved"], 4)
        with closing(sqlite3.connect(cfg["database"])) as db:
            self.assertEqual(db.execute("select count(*) from gigs").fetchone()[0], 4)

    def test_independent_parsers_overlap_but_database_writer_stays_serial(self):
        from fl_curiosity.fiverr.internals.bulk_details import (
            parse_gig as original_parse,
            save_gig as original_save,
        )

        cfg, items = self.config(n=2, budget=2)
        counters = {"parsers": 0, "parse_peak": 0, "writers": 0, "write_peak": 0}
        lock = threading.Lock()
        simultaneous = threading.Event()
        raw_files = set()

        def parse(input_path, output_path):
            with lock:
                raw_files.add(str(input_path))
                counters["parsers"] += 1
                counters["parse_peak"] = max(counters["parse_peak"], counters["parsers"])
                if counters["parsers"] >= 2:
                    simultaneous.set()
            try:
                simultaneous.wait(1)
                return original_parse(input_path, output_path)
            finally:
                with lock:
                    counters["parsers"] -= 1

        def save(*args, **kwargs):
            with lock:
                counters["writers"] += 1
                counters["write_peak"] = max(counters["write_peak"], counters["writers"])
            try:
                time.sleep(0.03)
                return original_save(*args, **kwargs)
            finally:
                with lock:
                    counters["writers"] -= 1

        with (
            patch("fl_curiosity.fiverr.internals.bulk_details.parse_gig", side_effect=parse),
            patch("fl_curiosity.fiverr.internals.bulk_details.save_gig", side_effect=save),
        ):
            result = self.run_bulk(cfg, items, requester=self.requester)
        self.assertTrue(result["complete"], result)
        self.assertEqual(2, len(raw_files))
        self.assertGreaterEqual(counters["parse_peak"], 2)
        self.assertLessEqual(counters["parse_peak"], cfg["workers"])
        self.assertEqual(1, counters["write_peak"])
        self.assertEqual(2, result["saved_gigs"])
        with closing(sqlite3.connect(cfg["database"])) as db:
            self.assertEqual(2, db.execute("SELECT count(*) FROM gigs").fetchone()[0])
            self.assertEqual([], db.execute("PRAGMA foreign_key_check").fetchall())
        again = self.run_bulk(
            cfg, items, requester=Mock(side_effect=AssertionError("resume must not fetch"))
        )
        self.assertTrue(again["complete"])
        self.assertEqual(2, again["requests_reserved"])

    def test_cancellation_waits_for_inflight_requests_and_resumes_cached_raws(self):
        cfg, items = self.config(n=5, budget=5)
        entered = threading.Event()
        release = threading.Event()
        lock = threading.Lock()
        counts = {"active": 0, "peak": 0}
        calls = {}

        def requester(url, config, credential):
            with lock:
                calls[url] = calls.get(url, 0) + 1
                counts["active"] += 1
                counts["peak"] = max(counts["peak"], counts["active"])
                if counts["active"] == cfg["workers"]:
                    entered.set()
            try:
                if not release.wait(5):
                    raise TimeoutError("test_request_release_missing")
                index = int(url[len(URL) :])
                body = self.body.replace(URL, url).replace("284708838", str(284708838 + index))
                return Mock(status_code=200, text=body, headers={})
            finally:
                with lock:
                    counts["active"] -= 1

        async def cancel():
            task = asyncio.create_task(
                run_bulk(
                    cfg,
                    items,
                    self.root / "run",
                    requester=requester,
                    credential_loader=Mock(return_value="TEST"),
                )
            )
            finished_before_release = []
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                for _ in range(2):
                    task.cancel()
                    await asyncio.sleep(0.03)
                    finished_before_release.append(task.done())
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            return finished_before_release

        with redirect_stderr(io.StringIO()):
            premature_completion = asyncio.run(cancel())
        self.assertEqual([False, False], premature_completion)
        self.assertEqual(0, counts["active"])
        self.assertEqual(cfg["workers"], counts["peak"])
        self.assertEqual(cfg["workers"], len(calls))
        result = self.run_bulk(cfg, items, requester=requester)
        self.assertTrue(result["complete"], result)
        self.assertEqual(5, len(calls))
        self.assertTrue(all(count == 1 for count in calls.values()), calls)
        self.assertEqual(5, result["saved_gigs"])
        self.assertEqual(5, result["requests_reserved"])

    def test_application_task_shutdown_joins_http_owners_before_returning(self):
        cfg, items = self.config(n=6, budget=6)
        entered = threading.Event()
        release = threading.Event()
        running = set()
        calls = {}
        lock = threading.Lock()

        def request(url, config, credential):
            with lock:
                running.add(url)
                calls[url] = calls.get(url, 0) + 1
            entered.set()
            try:
                if not release.wait(2):
                    raise RuntimeError("test_release_timeout")
                return self.requester(url, config, credential)
            finally:
                with lock:
                    running.remove(url)

        async def scenario():
            task = asyncio.create_task(
                run_bulk(
                    cfg,
                    items,
                    self.root / "run",
                    requester=request,
                    credential_loader=Mock(return_value="TEST"),
                )
            )
            try:
                while not entered.is_set():
                    await asyncio.sleep(0.005)
                targets = asyncio.all_tasks() - {asyncio.current_task()}
                for target in targets:
                    target.cancel()
                joined = asyncio.gather(*targets, return_exceptions=True)
                await asyncio.sleep(0.02)
                self.assertFalse(joined.done(), "HTTP owners are still running")
            finally:
                release.set()
                await joined
            self.assertTrue(task.cancelled())
            self.assertEqual(set(), running)

        asyncio.run(scenario())
        result = self.run_bulk(cfg, items, requester=request)
        self.assertTrue(result["complete"], result)
        self.assertEqual(6, len(calls))
        self.assertTrue(all(count == 1 for count in calls.values()))

    def test_configured_workers_are_not_capped_by_default_asyncio_executor(self):
        cfg, items = self.config(n=40, budget=40)
        cfg["workers"] = 40
        # A capped executor never fills the barrier; the timeout only absorbs a loaded machine.
        barrier = threading.Barrier(40, timeout=30)
        entered = set()
        lock = threading.Lock()

        def request(url, config, credential):
            with lock:
                entered.add(threading.get_ident())
            barrier.wait()
            return self.requester(url, config, credential)

        result = self.run_bulk(cfg, items, requester=request)
        self.assertEqual(40, len(entered))
        self.assertTrue(result["complete"], result)
        self.assertEqual(40, result["saved_gigs"])

    def test_budget_stops_acquisition_but_drains_downloaded_files(self):
        cfg, items = self.config(n=4, budget=2)
        result = self.run_bulk(cfg, items, requester=self.requester)
        self.assertEqual(self.calls, 2)
        self.assertEqual(result["saved_gigs"], 2)
        self.assertEqual(result["stop_reason"], "request_budget_exhausted")
        again = self.run_bulk(
            cfg, items, requester=Mock(side_effect=AssertionError("budget must persist"))
        )
        self.assertEqual(again["saved_gigs"], 2)
        self.assertEqual(again["requests_reserved"], 2)

    def test_failed_raw_is_retained_and_not_silently_retried(self):
        cfg, items = self.config(n=1, budget=1)
        request = Mock(return_value=Mock(status_code=403, text="<html>blocked</html>", headers={}))
        result = self.run_bulk(cfg, items, requester=request)
        self.assertFalse(result["complete"])
        self.assertEqual(result["failed_gigs"], 1)
        state = read_json(self.root / "run/state/000000.json")
        self.assertTrue(Path(state["raw_file"]).exists())
        again = self.run_bulk(
            cfg, items, requester=Mock(side_effect=AssertionError("no automatic re-payment"))
        )
        self.assertEqual(again["requests_reserved"], 1)
        self.assertEqual(again["failed_gigs"], 1)

    def test_low_disk_space_prevents_paid_reservation(self):
        cfg, items = self.config(n=1, budget=1)
        cfg["min_free_bytes"] = 2**62
        request = Mock(side_effect=AssertionError("no paid request with full disk"))
        result = self.run_bulk(cfg, items, requester=request)
        self.assertEqual(result["error"], "insufficient_free_disk_space")
        self.assertEqual(result["requests_reserved"], 0)
        request.assert_not_called()

    def test_public_file_api_resumes_relative_paths(self):
        from fl_curiosity.fiverr.internals.bulk_details import bulk_file

        cards = self.root / "public-cards.json"
        write_json(cards, [{"gig_id": 284708838, "details_url": URL + "0"}])
        request = {
            "collection_id": "file-api",
            "input_cards": os.path.relpath(cards),
            "database": os.path.relpath(self.root / "public.sqlite"),
            "run_directory": str(self.root / "public"),
            "max_gigs": 1,
            "max_requests": 1,
            "workers": 2,
            "source_history": "Public API regression: archived real payload",
        }
        inp = self.root / "input.json"
        out = self.root / "output.json"
        write_json(inp, request)

        async def offline(config, items, directory):
            return await run_bulk(
                config,
                items,
                directory,
                requester=self.requester,
                credential_loader=Mock(return_value="TEST"),
            )

        with patch("fl_curiosity.fiverr.internals.bulk_details.run_bulk", side_effect=offline):
            self.assertEqual(bulk_file(inp, out), out)
            self.assertTrue(read_json(out)["complete"])
            bulk_file(inp, out)
            self.assertTrue(read_json(out)["complete"])
        self.assertEqual(self.calls, 1)

    def test_request_interrupted_by_crash_fails_only_its_item(self):
        from datetime import datetime, timezone, timedelta

        class Crash(BaseException):
            pass

        cfg, items = self.config(n=3, budget=3)
        cfg["workers"] = 1

        def crash(url, *args):
            if url == URL + "0":
                raise Crash()
            return self.requester(url, *args)

        with self.assertRaises(Crash):
            self.run_bulk(cfg, items, requester=crash)
        journals = [
            p
            for p in (self.root / "run/raw").rglob("transport/*.json")
            if not p.name.endswith(".request.json")
        ]
        self.assertEqual(len(journals), 1)
        self.assertEqual(read_json(journals[0])["fetch_state"], "started")
        # Fresh journal: the outcome may still be pending, so the run must stop.
        fresh = self.run_bulk(
            cfg, items, requester=Mock(side_effect=AssertionError("no repaid request"))
        )
        self.assertEqual(fresh["error"], "acquisition_status_unknown_no_automatic_retry")
        raw = read_json(journals[0])
        raw["observed_at"] = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
        write_json(journals[0], raw)
        self.calls = 0
        result = self.run_bulk(cfg, items, requester=self.requester)
        self.assertIsNone(result["error"], result)
        self.assertEqual(result["saved_gigs"], 2)
        self.assertEqual(result["failed_gigs"], 1)
        self.assertEqual(self.calls, 2)
        self.assertEqual(result["requests_reserved"], 3)
        self.assertEqual(
            read_json(self.root / "run/state/000000.json")["error"],
            "acquisition_interrupted_no_automatic_retry",
        )


if __name__ == "__main__":
    unittest.main()
