"""Stopping a collector kills its process tree; no STOP files are read or written."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from fl_curiosity import stop


class StopTests(unittest.TestCase):
    def test_receipt_pid_reads_a_positive_integer_only(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "service.json"
            self.assertIsNone(stop.receipt_pid(path, "pid"))
            path.write_text(json.dumps({"pid": 42}))
            self.assertEqual(42, stop.receipt_pid(path, "pid"))
            path.write_text(json.dumps({"pid": "42"}))
            self.assertIsNone(stop.receipt_pid(path, "pid"))

    @unittest.skipIf(sys.platform == "win32", "POSIX tree walk")
    def test_kill_tree_kills_children_before_the_parent(self):
        run = Mock(
            side_effect=lambda command, **_: Mock(stdout="11\n" if command[-1] == "10" else "")
        )
        kill = Mock()
        with patch.object(stop.os, "name", "posix"):
            self.assertTrue(stop.kill_tree(10, run=run, kill=kill))
        self.assertEqual([11, 10], [call.args[0] for call in kill.call_args_list])

    @unittest.skipIf(sys.platform == "win32", "POSIX process")
    def test_kill_tree_ends_a_real_process_and_its_child(self):
        parent = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import subprocess,sys,time;"
                "subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
                "time.sleep(60)",
            ]
        )
        time.sleep(0.5)
        children = subprocess.run(
            ["pgrep", "-P", str(parent.pid)], capture_output=True, text=True
        ).stdout.split()
        self.assertTrue(stop.kill_tree(parent.pid))
        self.assertIsNotNone(parent.wait(5))
        for child in children:
            time.sleep(0.2)
            state = Path(f"/proc/{child}/stat")
            self.assertTrue(not state.exists() or state.read_text().split()[2] == "Z")

    def test_main_without_a_receipt_says_so(self):
        with tempfile.TemporaryDirectory() as folder:
            receipt = Path(folder) / "status.json"
            with patch.object(stop, "kill_tree") as kill:
                self.assertEqual(1, stop.main(["fiverr", "--receipt", str(receipt)]))
                kill.assert_not_called()
                receipt.write_text(json.dumps({"pid": 7}))
                kill.return_value = True
                self.assertEqual(0, stop.main(["fiverr", "--receipt", str(receipt)]))
                kill.assert_called_once_with(7)


if __name__ == "__main__":
    unittest.main()
