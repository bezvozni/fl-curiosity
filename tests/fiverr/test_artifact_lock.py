"""Real fresh-file lock contention, including Windows header initialization."""

import builtins
from concurrent.futures import ThreadPoolExecutor
import multiprocessing
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from fl_curiosity.tests.paths import STATE_TESTS
from fl_curiosity.artifacts import run_lock


def _lock_process(directory, start, active, messages):
    try:
        if not start.wait(10):
            raise TimeoutError("start")
        with run_lock(directory, wait_seconds=5):
            with active.get_lock():
                active.value += 1
                overlap = active.value != 1
            try:
                if overlap:
                    raise AssertionError("overlapping critical sections")
                time.sleep(0.015)
            finally:
                with active.get_lock():
                    active.value -= 1
        messages.put("ok")
    except BaseException as error:
        messages.put(type(error).__name__)
        raise


class ArtifactLockTests(unittest.TestCase):
    def setUp(self):
        root = STATE_TESTS
        root.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    @unittest.skipUnless(os.name == "nt", "Windows byte-range lock contract")
    def test_windows_can_lock_empty_file_before_initializing_header(self):
        import msvcrt

        path = self.root / "empty.lock"
        with path.open("a+b") as owner:
            self.assertEqual(0, path.stat().st_size)
            owner.seek(0)
            msvcrt.locking(owner.fileno(), msvcrt.LK_NBLCK, 1)
            with path.open("a+b") as contender:
                contender.seek(0)
                with self.assertRaises(OSError):
                    msvcrt.locking(contender.fileno(), msvcrt.LK_NBLCK, 1)
            owner.write(b"0")
            owner.flush()
            self.assertEqual(1, path.stat().st_size)

    @unittest.skipUnless(os.name == "nt", "Windows byte-range lock contract")
    def test_first_header_flush_is_already_excluded_by_real_os_lock(self):
        import msvcrt

        original_open = Path.open
        testcase = self
        flushes = []

        class TracedHandle:
            def __init__(self, handle, path):
                self.handle, self.path = handle, path

            def __getattr__(self, name):
                return getattr(self.handle, name)

            def flush(self):
                with builtins.open(self.path, "a+b") as contender:
                    contender.seek(0)
                    try:
                        msvcrt.locking(contender.fileno(), msvcrt.LK_NBLCK, 1)
                    except OSError:
                        flushes.append("protected")
                    else:
                        contender.seek(0)
                        msvcrt.locking(contender.fileno(), msvcrt.LK_UNLCK, 1)
                        testcase.fail("header flushed before acquiring byte-range lock")
                return self.handle.flush()

        def traced_open(path, *args, **kwargs):
            handle = original_open(path, *args, **kwargs)
            return TracedHandle(handle, path) if path.name == ".lock" else handle

        with patch.object(Path, "open", traced_open):
            with run_lock(self.root / "fresh", wait_seconds=1):
                self.assertEqual(["protected"], flushes)
        with run_lock(self.root / "fresh"):
            pass
        self.assertEqual(b"0", (self.root / "fresh/.lock").read_bytes())

    def test_fresh_lock_threads_exclude_each_other(self):
        for iteration in range(8):
            directory = self.root / f"threads-{iteration}"
            start = threading.Barrier(8)
            counter_lock = threading.Lock()
            active = 0

            def contender():
                nonlocal active
                start.wait(timeout=5)
                with run_lock(directory, wait_seconds=5):
                    with counter_lock:
                        active += 1
                        self.assertEqual(1, active)
                    try:
                        time.sleep(0.003)
                    finally:
                        with counter_lock:
                            active -= 1

            with ThreadPoolExecutor(max_workers=8) as pool:
                futures = [pool.submit(contender) for _ in range(8)]
                for future in futures:
                    future.result(timeout=10)
            self.assertEqual(0, active)

    def test_fresh_lock_processes_exclude_each_other(self):
        context = multiprocessing.get_context("spawn")
        start = context.Event()
        active = context.Value("i", 0)
        messages = context.Queue()
        processes = [
            context.Process(
                target=_lock_process, args=(str(self.root / "processes"), start, active, messages)
            )
            for _ in range(4)
        ]
        try:
            for process in processes:
                process.start()
            start.set()
            for process in processes:
                process.join(timeout=15)
                self.assertEqual(0, process.exitcode)
            self.assertEqual(["ok"] * 4, [messages.get(timeout=2) for _ in processes])
            self.assertEqual(0, active.value)
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)
                process.close()
            messages.close()
            messages.join_thread()

    def test_wait_timeout_and_release_after_body_exception(self):
        directory = self.root / "held"
        entered = threading.Event()
        release = threading.Event()

        def owner():
            with run_lock(directory):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("release")

        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(owner)
            try:
                self.assertTrue(entered.wait(2))
                with self.assertRaises(OSError):
                    with run_lock(directory):
                        self.fail("entered an owned critical section")
                began = time.monotonic()
                with self.assertRaises(OSError):
                    with run_lock(directory, wait_seconds=0.05):
                        self.fail("wait accepted an owned critical section")
                self.assertGreaterEqual(time.monotonic() - began, 0.05)
            finally:
                release.set()
            future.result(timeout=5)
        with self.assertRaisesRegex(ValueError, "body"):
            with run_lock(directory):
                raise ValueError("body")
        with run_lock(directory):
            pass


if __name__ == "__main__":
    unittest.main()
