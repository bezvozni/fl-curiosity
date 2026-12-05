"""Process death, durable replay and singleton supervision; no network or solver."""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from fl_curiosity.artifacts import run_lock
from fl_curiosity.freelancehunt import parser
from fl_curiosity.freelancehunt.db.save import JOURNAL_ROWS
from fl_curiosity.freelancehunt.internals.supervise import (
    supervise,
    supervisor_lock,
    worker_command,
)
from fl_curiosity.tests.freelancehunt.test_watch import project
from fl_curiosity.freelancehunt.internals.jobs import WatchStore
from fl_curiosity.freelancehunt.urls import entity
from fl_curiosity.tests.paths import REPO_ROOT, TMP_DIR

STATE = TMP_DIR / "fh-resilience-tests"


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        STATE.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=STATE)
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name) / "watch"
        self.database = Path(self.temp.name) / "native.sqlite"

    def test_worker_crash_restarts_same_queue_and_stop_waits_for_actual_exit(self):
        commands, clock = [], [0.0]

        class Child:
            def __init__(child, second):
                child.pid, child.second, child.calls = 1234, second, 0
                child.returncode = None

            def poll(child):
                child.calls += 1
                if child.second and child.calls == 1:
                    (self.folder / "STOP").write_text("operator stop", encoding="utf-8")
                    return None
                child.returncode = 0 if child.second else 17
                return child.returncode

        def spawn(command, **options):
            commands.append(command)
            return Child(len(commands) == 2)

        with (
            patch(
                "fl_curiosity.freelancehunt.internals.supervise.source_commit", return_value=None
            ),
            patch(
                "fl_curiosity.freelancehunt.internals.supervise.time.monotonic",
                side_effect=lambda: clock[0],
            ),
        ):
            state = supervise(
                folder=self.folder,
                database=self.database,
                workers=8,
                solve_challenges=True,
                popen=spawn,
                sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds),
            )
        self.assertEqual(len(commands), 2)
        self.assertEqual(commands[0], commands[1])
        self.assertIn("fl_curiosity.freelancehunt.internals.watch", commands[0])
        self.assertEqual(commands[0][4], str(REPO_ROOT / "run.py"))
        self.assertFalse(state["running"])
        self.assertEqual(state["last_exit"], 0)
        self.assertEqual(state["restarts"], 1)
        self.assertGreaterEqual(clock[0], 5)
        self.assertEqual((self.folder / "STOP").read_text(), "operator stop")

    def test_existing_worker_or_supervisor_lock_never_starts_a_duplicate(self):
        sleeps = []
        with run_lock(self.folder), patch("subprocess.Popen") as spawn:
            supervise(
                folder=self.folder,
                database=self.database,
                stop_requested=lambda: bool(sleeps),
                sleep=lambda seconds: sleeps.append(seconds),
            )
            spawn.assert_not_called()
        with supervisor_lock(self.folder), patch("subprocess.Popen") as spawn:
            with self.assertRaises(OSError):
                supervise(folder=self.folder, database=self.database)
            spawn.assert_not_called()

    def test_persistent_stop_survives_a_new_supervisor_invocation(self):
        self.folder.mkdir()
        (self.folder / "STOP").write_text("do not resume", encoding="utf-8")
        with patch("subprocess.Popen") as spawn:
            state = supervise(folder=self.folder, database=self.database)
            spawn.assert_not_called()
        self.assertEqual(state["phase"], "stopped")
        self.assertEqual((self.folder / "STOP").read_text(), "do not resume")

    def test_status_write_failure_does_not_spawn_another_live_child(self):
        from fl_curiosity.artifacts import write_json

        class Child:
            pid, returncode, calls = 4321, None, 0

            def poll(child):
                child.calls += 1
                if child.calls == 1:
                    return None
                (self.folder / "STOP").write_text("stop", encoding="utf-8")
                child.returncode = 0
                return 0

        def publish(path, value):
            if value.get("phase") == "running":
                raise OSError("temporary publication failure")
            write_json(path, value)

        with (
            patch(
                "fl_curiosity.freelancehunt.internals.supervise.source_commit", return_value=None
            ),
            patch("fl_curiosity.freelancehunt.internals.supervise.write_json", side_effect=publish),
            patch("subprocess.Popen", return_value=Child()) as spawn,
        ):
            state = supervise(folder=self.folder, database=self.database, sleep=lambda _: None)
        spawn.assert_called_once()
        self.assertEqual(state["phase"], "stopped")

    def test_hard_process_death_releases_lock_and_native_commit_replays_once(self):
        command = [
            sys.executable,
            "-X",
            "utf8",
            "-B",
            str(REPO_ROOT / "run.py"),
            "--module",
            "fl_curiosity.tests.freelancehunt.test_supervise",
            "--crash-fixture",
            self.temp.name,
        ]
        result = subprocess.run(command, capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 17, result.stderr.decode("utf-8", "replace"))
        with run_lock(self.folder):
            queue = WatchStore(self.folder, self.database)
            try:
                with closing(sqlite3.connect(self.database)) as db:
                    before = db.execute(JOURNAL_ROWS).fetchone()[0]
                queue.recover()
                job = queue.next_job()
                self.assertTrue(queue.capture_path(job["task"]).exists())
                queue.finish_entity(job)
                with closing(sqlite3.connect(self.database)) as db:
                    self.assertEqual(db.execute(JOURNAL_ROWS).fetchone()[0], before)
                    self.assertEqual(
                        db.execute("SELECT count(*) FROM acquisition_receipts").fetchone()[0], 1
                    )
                self.assertEqual(queue.snapshot()["queue"]["done"], 1)
            finally:
                queue.close()


def crash_fixture(path):
    path = Path(path).resolve()
    if path.parent != STATE.resolve():
        raise ValueError("fixture_must_stay_in_test_state")
    with run_lock(path / "watch"):
        queue = WatchStore(path / "watch", path / "native.sqlite")
        data = project()
        queue.store.start(parser.NAME, entity(data["url"])[2], kind="detail", fresh=True)
        job = queue.next_job()
        queue.store.finish = lambda *args, **kwargs: os._exit(17)
        queue.finish_entity(job, data)
    raise AssertionError("crash fixture did not exit")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--crash-fixture"]:
        crash_fixture(sys.argv[2])
    else:
        unittest.main()
