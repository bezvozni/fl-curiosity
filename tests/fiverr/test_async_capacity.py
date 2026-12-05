"""Admission bounds for large Fiverr inputs and configurable worker capacity."""

import threading
from pathlib import Path
import unittest

from fl_curiosity.tests.paths import STATE_TESTS
from fl_curiosity.fiverr.internals.config import search
from fl_curiosity.fiverr.fetch.providers import MAX_WORKERS, bounded_map


class CapacityTests(unittest.TestCase):
    def test_large_input_is_lazy_and_early_close_joins_admitted_requests(self):
        produced, entered, finished = [], [], []
        barrier = threading.Barrier(2, timeout=2)

        def source():
            for number in range(10000):
                produced.append(number)
                yield number

        def request(number):
            entered.append(number)
            try:
                barrier.wait()
                return number
            finally:
                finished.append(number)

        stream = bounded_map(request, source(), workers=2)
        self.assertIn(next(stream), (0, 1))
        self.assertEqual(2, len(produced))
        stream.close()
        self.assertEqual(2, len(entered))
        self.assertCountEqual(entered, finished)

    def test_worker_failure_does_not_admit_the_remaining_input(self):
        entered = []

        def request(number):
            entered.append(number)
            raise RuntimeError("controlled")

        with self.assertRaisesRegex(RuntimeError, "controlled"):
            list(bounded_map(request, range(10000), workers=2))
        self.assertLessEqual(len(entered), 2)

    def test_consumer_delay_does_not_admit_after_a_concurrent_failure(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch

        release = threading.Event()
        failed = threading.Event()
        produced = []

        class Executor(ThreadPoolExecutor):
            def submit(self, *args, **kwargs):
                future = super().submit(*args, **kwargs)
                future.add_done_callback(
                    lambda done: failed.set() if not done.cancelled() and done.exception() else None
                )
                return future

        def source():
            for number in range(10000):
                produced.append(number)
                yield number

        def request(number):
            if number == 1:
                if not release.wait(2):
                    raise RuntimeError("test_release_timeout")
                raise RuntimeError("controlled")
            return number

        with patch("fl_curiosity.fiverr.fetch.providers.ThreadPoolExecutor", Executor):
            stream = bounded_map(request, source(), workers=2)
            try:
                self.assertEqual(0, next(stream))
                release.set()
                self.assertTrue(failed.wait(2))
                with self.assertRaisesRegex(RuntimeError, "controlled"):
                    next(stream)
                self.assertEqual([0, 1], produced)
            finally:
                release.set()
                stream.close()

    def test_high_capacity_search_config_and_invalid_worker_types(self):
        config = {
            "provider": "hub",
            "timeout": 35,
            "country": "us",
            "session_number": 1,
            "query": "video editing",
            "workers": 64,
            "attempts": 1,
            "safety_pages": 100,
            "field_profile": "minimal-v1",
            "raw_only": False,
            "schema_version": 1,
        }
        search(config)
        self.assertEqual(256, MAX_WORKERS)
        for workers in (0, True, MAX_WORKERS + 1):
            with self.subTest(workers=workers), self.assertRaises(ValueError):
                list(bounded_map(lambda value: value, range(3), workers=workers))


class ParserConcurrencyTests(unittest.TestCase):
    def test_real_core_parsers_overlap_before_atomic_publication(self):
        from concurrent.futures import ThreadPoolExecutor
        import tempfile
        from unittest.mock import patch
        from fl_curiosity.fiverr.internals import gig
        from fl_curiosity.fiverr import parser
        from fl_curiosity.fiverr.contracts import write_json
        from fl_curiosity.tests.fiverr.test_fiverr_modules import AUDIT, URL

        root = STATE_TESTS
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as temp:
            folder = Path(temp)
            body = (AUDIT / "response.sanitized.html").read_text(encoding="utf-8")
            paths = []
            for i in range(2):
                url = URL + str(i)
                payload = parser.extract_json(
                    body.replace(URL, url).replace("284708838", str(284708838 + i)), url
                )
                path = folder / f"raw-{i}.json"
                write_json(
                    path,
                    {
                        "schema_version": 1,
                        "kind": "fiverr.gig.raw",
                        "ok": True,
                        "acquisition_id": f"parallel-{i}",
                        "url": url,
                        "observed_at": "2026-11-23T00:00:00Z",
                        "provider": "hub",
                        "payload": payload,
                    },
                )
                paths.append(path)
            # Isolate the parser's coarse lock from the separately tested fresh-lock initializer.
            guard = folder / "parsed/.artifact-write"
            guard.mkdir(parents=True)
            (guard / ".lock").write_bytes(b"0")
            simultaneous = threading.Barrier(2, timeout=2)
            original = gig._parse_gig

            def pure(*args, **kwargs):
                simultaneous.wait()
                return original(*args, **kwargs)

            with patch.object(gig, "_parse_gig", side_effect=pure):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = [
                        pool.submit(gig.parse_gig, path, folder / "parsed/gig.json")
                        for path in paths
                    ]
                    files = [future.result() for future in results]
            self.assertEqual(2, len(set(files)))
            self.assertTrue(all(path.exists() for path in files))
