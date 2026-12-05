"""Bounded HTTP shot workers and an async interface over the same owned pool."""

import asyncio
from contextlib import contextmanager
import threading
import unittest
from unittest.mock import patch

from fl_curiosity.freelancehunt.legacy.profiles import select_profile
from fl_curiosity.freelancehunt.internals.pool import shot_pool
from fl_curiosity.tests.paths import REPO_ROOT


class WorkerTests(unittest.TestCase):
    def test_twelve_distinct_worker_routes_and_thread_owned_sessions(self):
        opened, closed, routes = {}, {}, {}
        barrier = threading.Barrier(12, timeout=3)

        @contextmanager
        def session(*, profile_id, provider, **options):
            opened[profile_id] = threading.get_ident()
            routes[profile_id] = provider
            try:

                def collect(target, **options):
                    self.assertEqual(opened[profile_id], threading.get_ident())
                    barrier.wait()
                    return {"target": target}

                yield collect
            finally:
                closed[profile_id] = threading.get_ident()

        self.assertEqual(31, select_profile(profile_id=31)["profile_id"])
        with patch("fl_curiosity.freelancehunt.internals.pool.shot_session", side_effect=session):
            with shot_pool(workers=12, providers=tuple(f"route-{i}" for i in range(12))) as run:
                result = list(run({"kind": "employer", "target": str(i)} for i in range(12)))
        self.assertEqual(12, len(result))
        self.assertTrue(all("data" in r for r in result))
        self.assertEqual(opened, closed)
        self.assertEqual(12, len(set(opened.values())))
        self.assertEqual(12, len(set(routes.values())))

    def test_lazy_input_early_close_drains_only_submitted_jobs(self):
        produced, called, closed = [], [], []

        @contextmanager
        def session(*, profile_id, **options):
            try:

                def collect(target, **options):
                    called.append(target)
                    return target

                yield collect
            finally:
                closed.append(profile_id)

        def jobs():
            for i in range(10000):
                produced.append(i)
                yield {"kind": "employer", "target": str(i)}

        with patch("fl_curiosity.freelancehunt.internals.pool.shot_session", side_effect=session):
            with shot_pool(profile_ids=(0, 1)) as run:
                stream = run(jobs())
                first = next(stream)
                self.assertIn("data", first)
                self.assertLessEqual(len(produced), 2)
                stream.close()
                self.assertEqual(2, len(called))
                self.assertEqual(1, len(list(run([{"kind": "employer", "target": "next"}]))))
        self.assertEqual(2, len(closed))

    def test_slow_proxy_does_not_leave_a_ready_worker_idle(self):
        release = threading.Event()
        timer = threading.Timer(0.25, release.set)

        @contextmanager
        def session(*, profile_id, **options):
            def collect(target, **options):
                if target == "slow":
                    release.wait(1)
                return target

            yield collect

        jobs = [{"kind": "employer", "target": value} for value in ["slow", "fast-1", "fast-2"]]
        with patch("fl_curiosity.freelancehunt.internals.pool.shot_session", side_effect=session):
            with shot_pool(workers=2) as run:
                stream = run(jobs)
                try:
                    self.assertEqual("fast-1", next(stream)["data"])
                    timer.start()
                    self.assertEqual("fast-2", next(stream)["data"])
                finally:
                    timer.cancel()
                    release.set()
                    stream.close()

    def test_invalid_workers_and_duplicate_routes_fail_before_session(self):
        with patch("fl_curiosity.freelancehunt.internals.pool.shot_session") as opened:
            for workers in (0, True, 257):
                with self.subTest(workers=workers), self.assertRaises(ValueError):
                    with shot_pool(workers=workers):
                        pass
            with self.assertRaises(ValueError):
                with shot_pool(workers=2, providers=("same", "same")):
                    pass
            opened.assert_not_called()

    def test_public_showcase_dispatcher_preserves_raw_callback(self):
        from types import SimpleNamespace
        from fl_curiosity.freelancehunt.internals.pool import shots

        captured = []
        raw = {"url": "https://freelancehunt.com/showcase/work/example/1.html"}

        def capture(target, *, fetch, on_raw=None):
            if on_raw:
                on_raw(raw)
            return {"files": [], "complete": True}

        from dataclasses import replace
        from fl_curiosity.freelancehunt.entities import BY_KIND

        showcase = replace(BY_KIND["showcase"], shot=capture)
        with patch.dict(BY_KIND, {"showcase": showcase}):
            value = shots(
                raw["url"],
                kind="showcase",
                open_page=None,
                fetch=SimpleNamespace(file=lambda *args: None),
                on_raw=captured.append,
            )
        self.assertEqual([raw], captured)
        self.assertTrue(value["complete"])


class AsyncWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_async_pool_keeps_loop_responsive_and_closes_inflight_on_cancel(self):
        from fl_curiosity.freelancehunt.internals.async_pool import async_shot_pool

        started = threading.Event()
        release = threading.Event()
        opened, closed = [], []

        @contextmanager
        def session(*, profile_id, **options):
            opened.append(threading.get_ident())
            try:

                def collect(target, **options):
                    started.set()
                    if not release.wait(3):
                        raise RuntimeError("test_release_timeout")
                    return {"target": target}

                yield collect
            finally:
                closed.append(threading.get_ident())

        async def capture():
            async with async_shot_pool(workers=1) as run:
                async for event in run([{"kind": "employer", "target": "one"}]):
                    return event

        with patch("fl_curiosity.freelancehunt.internals.pool.shot_session", side_effect=session):
            task = asyncio.create_task(capture())
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 1))
                await asyncio.sleep(0.01)
                task.cancel()
                await asyncio.sleep(0.02)
                self.assertFalse(task.done(), "cleanup must wait for the in-flight HTTP owner")
            finally:
                release.set()
                with self.assertRaises(asyncio.CancelledError):
                    await task
        self.assertEqual(opened, closed)

    async def test_cancellation_during_pool_exit_keeps_event_loop_alive(self):
        from fl_curiosity.freelancehunt.internals.async_pool import async_shot_pool
        import time

        release = threading.Event()
        exiting = asyncio.Event()
        ticks = []

        @contextmanager
        def session(*, profile_id, **options):
            def collect(target, **options):
                if target == "slow":
                    release.wait(0.5)
                return target

            yield collect

        async def capture():
            async with async_shot_pool(workers=2) as run:
                jobs = [{"kind": "employer", "target": value} for value in ["fast", "slow"]]
                async for event in run(jobs):
                    exiting.set()
                    break

        async def heartbeat():
            await asyncio.sleep(0.03)
            ticks.append(time.monotonic())
            release.set()

        with patch("fl_curiosity.freelancehunt.internals.pool.shot_session", side_effect=session):
            task = asyncio.create_task(capture())
            await asyncio.wait_for(exiting.wait(), 1)
            await asyncio.sleep(0.01)
            started = time.monotonic()
            beat = asyncio.create_task(heartbeat())
            task.cancel()
            try:
                with self.assertRaises(asyncio.CancelledError):
                    await task
                await beat
            finally:
                release.set()
            self.assertLess(ticks[0] - started, 0.2, "pool cleanup blocked the event loop")

    def test_application_shutdown_cannot_cancel_the_cleanup_operation(self):
        import subprocess
        import sys
        import textwrap

        script = textwrap.dedent("""
            import asyncio, threading
            from concurrent.futures import ThreadPoolExecutor
            from unittest.mock import patch
            from fl_curiosity.freelancehunt.internals.async_pool import async_shot_pool
            release = threading.Event()
            queued = threading.Event()
            finished = threading.Event()
            class Default(ThreadPoolExecutor):
                count = 0
                def submit(self, *args, **kwargs):
                    self.count += 1
                    future = super().submit(*args, **kwargs)
                    if self.count == 2: queued.set()
                    return future
            class Controller(ThreadPoolExecutor):
                def shutdown(self, *args, **kwargs):
                    value = super().shutdown(*args, **kwargs)
                    finished.set()
                    return value
            async def scenario():
                loop = asyncio.get_running_loop()
                loop.set_default_executor(Default(max_workers=1))
                holding = loop.run_in_executor(None, release.wait, 2)
                async def owner():
                    async with async_shot_pool(workers=1): pass
                with patch('fl_curiosity.freelancehunt.internals.async_pool.ThreadPoolExecutor', Controller):
                    task = asyncio.create_task(owner())
                    for _ in range(200):
                        if queued.is_set(): break
                        await asyncio.sleep(.005)
                    assert queued.is_set()
                    targets = asyncio.all_tasks() - {asyncio.current_task()}
                    for target in targets: target.cancel()
                    release.set()
                    await asyncio.gather(*targets, return_exceptions=True)
                    assert finished.is_set(), 'owner returned before controller closed'
                    await holding
            try:
                asyncio.run(scenario())
            finally:
                release.set()
        """)
        script = (
            "import runpy; runpy.run_path("
            + repr(str(REPO_ROOT / "run.py"))
            + ", run_name='bootstrap')\n"
            + script
        )
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", "-c", script],
            cwd=REPO_ROOT.parent,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(0, result.returncode, result.stderr)

    async def test_async_mixed_shots_share_pool_and_keep_raw_callback(self):
        from fl_curiosity.freelancehunt.internals.async_pool import async_shot_pool

        captured = []

        @contextmanager
        def session(*, profile_id, **options):
            owner = threading.get_ident()

            def collect(target, **options):
                self.assertEqual(owner, threading.get_ident())
                if options.get("on_raw"):
                    options["on_raw"]({"url": str(target)})
                return [{"value": target}] if isinstance(target, list) else {"value": target}

            yield collect

        jobs = [
            {"kind": "project", "target": "project"},
            {"kind": "projects", "target": [192]},
            {"kind": "employer", "target": "employer"},
            {"kind": "freelancer", "target": "freelancer"},
            {"kind": "showcase", "target": "showcase"},
        ]
        with patch("fl_curiosity.freelancehunt.internals.pool.shot_session", side_effect=session):
            async with async_shot_pool(
                workers=2, on_raw=lambda worker, job, raw: captured.append(job["kind"])
            ) as run:
                result = [event async for event in run(iter(jobs))]
        self.assertEqual(5, len(result))
        self.assertTrue(all("data" in event for event in result))
        self.assertCountEqual([j["kind"] for j in jobs], captured)
