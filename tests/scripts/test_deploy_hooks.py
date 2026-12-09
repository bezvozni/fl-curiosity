"""The deploy hooks stop collectors only by fresh receipts and confirm a restart by new ones."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import deploy_hooks as hooks

T0 = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def write_receipt(data, site, pid, moment):
    folder = Path(data) / site / "collect"
    folder.mkdir(parents=True, exist_ok=True)
    body = {"pid": pid, "updated_at": moment.isoformat(), "fetched": 0}
    (folder / "status.json").write_text(json.dumps(body), encoding="utf-8")


class Hooks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.killed = []
        self.ran = []

    def tearDown(self):
        self.tmp.cleanup()

    def kill(self, pid):
        self.killed.append(pid)
        return True

    def run_task(self, command, **_):
        self.ran.append(command)
        return subprocess.CompletedProcess(command, 0, "SUCCESS", "")

    def restart(self, sites=("upwork", "fiverr")):
        return hooks.restart(
            self.data, "Earnings Collectors", sites, 600,
            clock=lambda: T0, kill=self.kill, run=self.run_task,
        )  # fmt: skip

    def test_restart_stops_fresh_collectors_and_runs_the_task(self):
        write_receipt(self.data, "upwork", 11, T0 - timedelta(seconds=5))
        write_receipt(self.data, "fiverr", 22, T0 - timedelta(seconds=30))
        self.assertEqual(self.restart(), 0)
        self.assertEqual(self.killed, [11, 22])
        self.assertEqual(self.ran, [["schtasks", "/Run", "/TN", "Earnings Collectors"]])
        marker = json.loads((self.data / hooks.MARKER).read_text(encoding="utf-8"))
        self.assertEqual(marker["stopped"], {"upwork": 11, "fiverr": 22})

    def test_stale_or_missing_receipt_kills_nothing(self):
        write_receipt(self.data, "upwork", 11, T0 - timedelta(hours=2))
        self.assertEqual(self.restart(), 0)
        self.assertEqual(self.killed, [])
        self.assertEqual(len(self.ran), 1)

    def test_health_waits_for_new_receipts_from_new_processes(self):
        write_receipt(self.data, "upwork", 11, T0 - timedelta(seconds=5))
        write_receipt(self.data, "fiverr", 22, T0 - timedelta(seconds=5))
        self.restart()
        self.assertEqual(len(hooks.problems(self.data, ("upwork", "fiverr"))), 2)
        write_receipt(self.data, "upwork", 11, T0 + timedelta(seconds=5))
        write_receipt(self.data, "fiverr", 33, T0 + timedelta(seconds=5))
        self.assertEqual(
            hooks.problems(self.data, ("upwork", "fiverr")),
            ["upwork: receipt from a process that ran before the restart"],
        )
        write_receipt(self.data, "upwork", 44, T0 + timedelta(seconds=9))
        self.assertEqual(hooks.problems(self.data, ("upwork", "fiverr")), [])

    def test_health_rejects_a_hung_process_that_was_not_stopped(self):
        write_receipt(self.data, "upwork", 11, T0 - timedelta(hours=2))
        self.restart(("upwork",))
        write_receipt(self.data, "upwork", 11, T0 + timedelta(seconds=5))
        self.assertEqual(
            hooks.problems(self.data, ("upwork",)),
            ["upwork: receipt from a process that ran before the restart"],
        )

    def test_health_with_a_sha_needs_a_launch_of_that_commit(self):
        self.restart(("upwork",))
        write_receipt(self.data, "upwork", 55, T0 + timedelta(seconds=5))
        launch = {
            "at": (T0 + timedelta(seconds=2)).isoformat(),
            "commit": "aaa",
            "argv": ["run.py", "--module", "fl_curiosity.runs.upwork_collect"],
        }
        with (self.data / hooks.LAUNCHES).open("w", encoding="utf-8") as handle:
            handle.write(json.dumps(launch) + "\n")
        self.assertEqual(hooks.problems(self.data, ("upwork",), "aaa"), [])
        self.assertEqual(
            hooks.problems(self.data, ("upwork",), "bbbbbbbbb"),
            ["upwork: no launch of bbbbbbb since the restart"],
        )

    def test_health_without_restart_fails(self):
        self.assertEqual(hooks.main(["health", "--data", str(self.data)]), 1)


if __name__ == "__main__":
    unittest.main()
