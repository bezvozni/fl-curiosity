"""Offline lifecycle checks for the native Upwork watch supervisor."""

from contextlib import redirect_stdout
import errno
import http.client
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, Mock, patch
import urllib.error

from fl_curiosity.artifacts import read_json, run_lock, write_json
from fl_curiosity.upwork import service, watch
from fl_curiosity.tests.paths import STATE_TESTS


class Clock:
    def __init__(self):
        self.value = 1000.0
        self.sleeps = []
        self.after_sleep = None

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.value += seconds
        self.sleeps.append(seconds)
        if self.after_sleep:
            self.after_sleep()


class ServiceTests(unittest.TestCase):
    def setUp(self):
        root = STATE_TESTS
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.args = watch.arguments(
            ["--state", str(self.root / "state"), "--db", str(self.root / "orders.sqlite")]
        )
        self.clock = Clock()
        self.launch = Mock()
        self.ready = Mock(return_value=True)

    def child(self, code, pid=123):
        return Mock(pid=pid, poll=Mock(return_value=code))

    def run_service(self):
        return service.run_service(
            self.args,
            launch=self.launch,
            ready=self.ready,
            clock=self.clock.now,
            monotonic=self.clock.now,
            sleep=self.clock.sleep,
        )

    def receipt(self):
        return read_json(self.args.state / "service.json")

    def test_crashes_back_off_then_resume_without_changing_collection_options(self):
        self.launch.side_effect = [self.child(1), self.child(-1073741819), self.child(0)]
        self.assertEqual(self.run_service(), 0)
        self.assertEqual(self.launch.call_count, 3)
        self.assertEqual(sum(self.clock.sleeps), 90)
        self.assertEqual(self.receipt()["status"], "complete")
        self.assertEqual(self.receipt()["restarts"], 2)
        calls = self.launch.call_args_list
        self.assertEqual(calls[0].args[0], calls[1].args[0])
        self.assertTrue((self.args.state / "service.stdout.log").exists())

    def test_backoff_is_bounded_and_long_running_child_resets_it(self):
        children = [self.child(1) for _ in range(7)]
        delayed = Mock(pid=456)
        delayed.poll.side_effect = [None] * 300 + [1]
        children.extend((delayed, self.child(0)))
        self.launch.side_effect = children
        statuses = []
        original = service.write_json

        def save(path, receipt):
            if receipt["status"] == "retrying":
                statuses.append(receipt["next_retry_at"] - self.clock.now())
            original(path, receipt)

        with patch.object(service, "write_json", side_effect=save):
            self.run_service()
        self.assertEqual(statuses, [30, 60, 120, 240, 480, 900, 900, 30])

    def test_hub_unavailable_or_draining_never_starts_target_until_ready(self):
        self.ready.side_effect = [False, False, True]
        self.launch.return_value = self.child(0)
        self.run_service()
        self.assertEqual(sum(self.clock.sleeps), 10)
        self.assertEqual(self.ready.call_count, 3)
        self.launch.assert_called_once()

    def test_stop_before_start_prevents_hub_and_child_calls(self):
        self.args.state.mkdir()
        (self.args.state / "STOP").touch()
        self.run_service()
        self.ready.assert_not_called()
        self.launch.assert_not_called()
        self.assertEqual(self.receipt()["status"], "stopped")

    def test_stop_interrupts_hub_wait(self):
        self.ready.return_value = False
        self.clock.after_sleep = lambda: (self.args.state / "STOP").touch()
        self.run_service()
        self.assertEqual(sum(self.clock.sleeps), 1)
        self.launch.assert_not_called()

    def test_stop_interrupts_crash_backoff(self):
        self.launch.return_value = self.child(1)
        self.clock.after_sleep = lambda: (self.args.state / "STOP").touch()
        self.run_service()
        self.launch.assert_called_once()
        self.assertEqual(sum(self.clock.sleeps), 1)
        self.assertEqual(self.receipt()["status"], "stopped")

    def test_stop_during_child_waits_for_exit_without_termination(self):
        child = Mock(pid=123)
        child.poll.side_effect = [None, None, 1]
        self.launch.return_value = child

        def stop_after_complete():
            (self.args.state / "STOP").touch()
            write_json(
                self.args.state / "worker.json",
                dict(pid=123, started_at=self.clock.now(), outcome="complete", exit_code=0),
            )

        self.clock.after_sleep = stop_after_complete
        self.run_service()
        self.assertEqual(child.poll.call_count, 3)
        child.terminate.assert_not_called()
        child.kill.assert_not_called()
        self.assertEqual(self.receipt()["status"], "stopped")

    def test_keyboard_interrupt_requests_drain_and_waits_for_owned_child(self):
        child = Mock(pid=123)
        child.poll.side_effect = [None, None, 0]
        self.launch.return_value = child
        interrupted = [False]
        original_sleep = self.clock.sleep

        def pause(seconds):
            if not interrupted[0]:
                interrupted[0] = True
                raise KeyboardInterrupt
            original_sleep(seconds)

        service.run_service(
            self.args,
            launch=self.launch,
            ready=self.ready,
            clock=self.clock.now,
            monotonic=self.clock.now,
            sleep=pause,
        )
        self.assertTrue((self.args.state / "STOP").exists())
        self.assertEqual(child.poll.call_count, 3)
        child.kill.assert_not_called()

    def test_fatal_exit_writes_a_report_and_restarts_after_a_long_pause(self):
        self.launch.side_effect = [self.child(2), self.child(0)]
        self.assertEqual(self.run_service(), 0)
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual(sum(self.clock.sleeps), service.BLOCKED_RETRY_SECONDS)
        self.assertEqual(self.receipt()["status"], "complete")
        reports = sorted((self.args.state / "incidents").glob("*-service-exit-1.json"))
        self.assertEqual(len(reports), 1)
        report = read_json(reports[0])
        self.assertEqual(report["exit_code"], 2)
        self.assertEqual(report["outcome"], "blocked")

    def test_fresh_blocked_worker_survives_cleanup_failure_exit_one(self):
        calls = []

        def launch(*args, **kwargs):
            calls.append(True)
            if len(calls) == 1:
                write_json(
                    self.args.state / "worker.json",
                    dict(pid=123, started_at=self.clock.now(), outcome="blocked", exit_code=2),
                )
                return self.child(1)
            return self.child(0, pid=124)

        self.launch.side_effect = launch
        self.run_service()
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual(sum(self.clock.sleeps), service.BLOCKED_RETRY_SECONDS)

    def test_fresh_fatal_result_survives_failure_to_write_worker_receipt(self):
        calls = []

        def launch(*args, **kwargs):
            calls.append(True)
            if len(calls) == 1:
                write_json(self.args.state / "result.json", {"fatal": True, "head_cycles": 7})
                return self.child(1)
            return self.child(0, pid=124)

        self.launch.side_effect = launch
        self.run_service()
        self.assertEqual(self.launch.call_count, 2)
        report = read_json(next((self.args.state / "incidents").glob("*-service-exit-1.json")))
        self.assertEqual(report["result"], {"fatal": True, "head_cycles": 7})

    def test_crash_report_keeps_frames_and_types_but_never_messages(self):
        def launch(*args, stderr, **kwargs):
            stderr.write(
                b"Traceback (most recent call last):\n"
                b'  File "D:\\x\\fl_curiosity\\upwork\\watch.py", line 905, in run_watch\n'
                b"    watch.accept(role, task, acquired, observation)\n"
                b"fl_curiosity.store.LostClaim: http://user:secret@proxy.example:8080 lost\n"
            )
            stderr.flush()
            return self.child(1)

        children = iter([None, self.child(0, pid=124)])

        def dispatch(*args, **kwargs):
            first = next(children)
            return launch(*args, **kwargs) if first is None else first

        self.launch.side_effect = dispatch
        self.run_service()
        raw = next((self.args.state / "incidents").glob("*-service-exit-1.json")).read_text()
        report = json.loads(raw)
        self.assertEqual(report["traceback_frames"], ["watch.py:905:run_watch"])
        self.assertEqual(report["exception_types"], ["fl_curiosity.store.LostClaim"])
        self.assertNotIn("secret", raw)
        self.assertNotIn("proxy.example", raw)

    def test_stale_foreign_receipts_do_not_classify_new_crash_as_blocked(self):
        self.args.state.mkdir()
        write_json(self.args.state / "result.json", {"fatal": True})
        write_json(
            self.args.state / "worker.json",
            dict(pid=123, started_at=999, outcome="blocked", exit_code=2),
        )
        self.launch.side_effect = [self.child(1), self.child(0)]
        self.run_service()
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual(self.receipt()["status"], "complete")

    def test_stale_future_receipt_with_reused_pid_cannot_block_new_crash(self):
        self.args.state.mkdir()
        write_json(
            self.args.state / "worker.json",
            dict(pid=123, started_at=2000, outcome="blocked", exit_code=2),
        )
        self.launch.side_effect = [self.child(1), self.child(0)]
        self.run_service()
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual(self.receipt()["status"], "complete")

    def test_completed_receipt_prevents_repeating_bounded_run_after_cleanup_failure(self):
        calls = []

        def launch(*args, **kwargs):
            calls.append(True)
            if len(calls) == 1:
                write_json(
                    self.args.state / "worker.json",
                    dict(pid=123, started_at=self.clock.now(), outcome="complete", exit_code=0),
                )
                return self.child(1)
            return self.child(0)

        self.launch.side_effect = launch
        self.run_service()
        self.launch.assert_called_once()
        self.assertEqual(self.receipt()["status"], "complete")
        self.assertEqual(self.receipt()["last_exit_code"], 1)

    def test_duplicate_service_cannot_start_child_or_replace_receipt(self):
        self.args.state.mkdir()
        write_json(self.args.state / "service.json", {"owner": "preserved"})
        with run_lock(self.args.state / "service-owner"):
            with self.assertRaises(OSError):
                self.run_service()
        self.launch.assert_not_called()
        self.assertEqual(self.receipt(), {"owner": "preserved"})

    def test_surviving_worker_locks_delay_child_launch_until_release(self):
        directories = (
            self.args.db.parent / (self.args.db.name + ".details-worker"),
            self.args.state / "controller",
        )
        for directory in directories:
            with self.subTest(lock=directory.name):
                self.launch.reset_mock()
                self.launch.return_value = self.child(0)
                lock = run_lock(directory)
                lock.__enter__()
                held = [True]

                def release():
                    if held[0]:
                        self.launch.assert_not_called()
                        lock.__exit__(None, None, None)
                        held[0] = False

                self.clock.after_sleep = release
                try:
                    self.run_service()
                finally:
                    release()
                    self.clock.after_sleep = None
                self.launch.assert_called_once()

    def test_worker_lock_io_error_is_not_mislabeled_as_a_live_worker(self):
        with patch.object(service, "run_lock", side_effect=OSError(errno.EIO, "disk failure")):
            with self.assertRaises(OSError):
                service.worker_available(self.args)

    def test_native_abrupt_exit_restarts_and_appends_existing_logs(self):
        launches = []

        def launch(command, **options):
            number = len(launches)
            launches.append(command)
            script = (
                f"import os; os.write(1,b'attempt{number}\\n'); "
                f"os._exit({17 if number == 0 else 0})"
            )
            return subprocess.Popen([sys.executable, "-X", "utf8", "-B", "-c", script], **options)

        def pause(seconds):
            self.clock.sleep(seconds)
            time.sleep(0.01)

        self.assertEqual(
            service.run_service(
                self.args,
                launch=launch,
                ready=self.ready,
                sleep=pause,
                monotonic=self.clock.now,
                clock=self.clock.now,
            ),
            0,
        )
        self.assertEqual(len(launches), 2)
        self.assertEqual(
            (self.args.state / "service.stdout.log").read_bytes(), b"attempt0\nattempt1\n"
        )
        self.assertEqual(self.receipt()["restarts"], 1)
        self.assertEqual(self.receipt()["status"], "complete")

    def test_command_is_native_absolute_and_preserves_every_validated_option(self):
        args = watch.arguments(
            [
                "--db",
                "relative/orders.sqlite",
                "--state",
                "relative/state",
                "--provider",
                "opera-pool",
                "--workers",
                "12",
                "--poll",
                "20",
                "--max-poll",
                "75",
                "--per-ip",
                "25",
                "--max-requests",
                "7",
                "--solve-challenges",
            ]
        )
        command = service.command(args)
        self.assertEqual(command[6:8], ["fl_curiosity.monitored", "fl_curiosity.upwork.watch"])
        self.assertTrue(Path(command[4]).is_absolute())
        # The launcher of this very checkout, whatever its folder is called.
        self.assertEqual(Path(command[4]), Path(service.__file__).resolve().parents[1] / "run.py")
        self.assertTrue(Path(command[4]).is_file())
        other = Path("D:/coding-agents/earnings/headless/fl-curiosity-main")
        with patch.object(service, "CHECKOUT", other):
            self.assertEqual(service.command(args)[4], str(other / "run.py"))
        index = command.index("--db")
        restored = watch.arguments(command[index:])
        self.assertEqual(restored.db, args.db.resolve())
        self.assertEqual(restored.state, args.state.resolve())
        for key in (
            "provider",
            "workers",
            "poll",
            "max_poll",
            "per_ip",
            "max_requests",
            "solve_challenges",
        ):
            self.assertEqual(getattr(restored, key), getattr(args, key))

    def test_hub_readiness_has_no_lease_or_environment_proxy(self):
        opener = MagicMock()
        gw_response = Mock(status=200)
        gw_response.read.return_value = b'{"ok":true,"draining":false}'
        opener.open.return_value.__enter__.return_value = gw_response
        with patch.object(service.urllib.request, "build_opener", return_value=opener) as build:
            self.assertTrue(service.hub_ready())
        self.assertEqual(build.call_args.args[0].proxies, {})
        opener.open.assert_called_once_with(service.GATEWAY_HEALTH, timeout=3)
        gw_response.read.assert_called_once_with(65537)

    def test_hub_readiness_rejects_errors_maintenance_oversize_and_bad_schema(self):
        opener = MagicMock()
        gw_bad = Mock(status=200)
        opener.open.return_value.__enter__.return_value = gw_bad
        with patch.object(service.urllib.request, "build_opener", return_value=opener):
            for raw in (
                b'{"ok":false,"draining":true}',
                b'{"ok":true,"draining":true}',
                b"[]",
                b"invalid",
                b" " * 65537,
            ):
                gw_bad.read.return_value = raw
                self.assertFalse(service.hub_ready())
            for error in (urllib.error.URLError("offline"), http.client.IncompleteRead(b"part")):
                opener.open.side_effect = error
                self.assertFalse(service.hub_ready())

    def test_watch_receipts_distinguish_fatal_complete_stop_and_crash(self):
        for label in ("blocked", "complete", "stopped", "crashed"):
            with self.subTest(label=label):
                state = self.root / label
                state.mkdir()
                if label == "stopped":
                    (state / "STOP").touch()
                options = dict(return_value={"fatal": label == "blocked"})
                if label == "crashed":
                    options = dict(side_effect=OSError("transient close failure"))
                argv = [
                    "--db",
                    str(self.root / f"{label}.sqlite"),
                    "--state",
                    str(state),
                    "--max-requests",
                    "1",
                ]
                with patch.object(watch, "run_watch", **options), redirect_stdout(io.StringIO()):
                    if label == "crashed":
                        with self.assertRaises(OSError):
                            watch.main(argv)
                    else:
                        self.assertEqual(watch.main(argv), 2 if label == "blocked" else 0)
                receipt = read_json(state / "worker.json")
                self.assertEqual(receipt["outcome"], label)
                self.assertEqual(receipt["exit_code"], {"blocked": 2, "crashed": 1}.get(label, 0))
                self.assertIn("ended_at", receipt)


if __name__ == "__main__":
    unittest.main()
