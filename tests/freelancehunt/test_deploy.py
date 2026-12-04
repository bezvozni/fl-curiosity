"""Freelancehunt deploy: drain, switch, verify, roll back; the user's STOP is untouched."""

from pathlib import Path
import tempfile
import unittest

from fl_parsing.artifacts import read_json, run_lock, write_json
from fl_parsing.freelancehunt.deploy import DeployError, Deployer


class FakeSystem:
    def __init__(self, test):
        self.test, self.clock, self.bad, self.head = test, 1000.0, set(), None
        self.launched, self.calls = [], []

    def git(self, *args, cwd=None):
        self.calls.append(args)
        if args[0] == "rev-parse":
            return "commit-" + args[2].split("^")[0]
        if args[0] == "worktree" and args[1] == "add":
            Path(args[3]).mkdir()
            self.head = args[4]
        if args[0] == "checkout":
            self.head = args[3]
        return ""

    def launch(self, prod, data, workers, solve):
        watch = data / "freelancehunt" / "watch"
        self.test.assertFalse((watch / "DRAIN").exists())
        self.launched.append((self.head, workers, solve))
        write_json(
            watch / "process.json",
            {
                "running": True,
                "fatal": self.head in self.bad,
                "started_at": self.clock,
                "updated_at": self.clock + 300,
                "source_commit": self.head,
            },
        )
        write_json(watch / "supervisor.json", {"restarts": 0})

    def sleep(self, seconds):
        self.clock += seconds

    def now(self):
        return self.clock


class DeployTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.system = FakeSystem(self)
        self.deployer = Deployer(self.system, root / "prod", root / "data")
        self.watch = self.deployer.watch
        self.watch.mkdir(parents=True)

    def test_deploy_and_rollback_record_releases(self):
        self.deployer.deploy("fh-1", workers=3, solve=True)
        self.deployer.deploy("fh-2")
        self.deployer.rollback()
        self.assertEqual(
            [head for head, _, _ in self.system.launched],
            ["commit-fh-1", "commit-fh-2", "commit-fh-1"],
        )
        self.assertEqual(self.system.launched[0][1:], (3, True))
        record = read_json(self.deployer.record_path)
        self.assertEqual(record, {"previous": "fh-2", "current": "fh-1"})

    def test_user_stop_refuses_and_survives(self):
        (self.watch / "STOP").write_text("user")
        with self.assertRaisesRegex(DeployError, "STOP"):
            self.deployer.deploy("fh-1")
        self.assertEqual((self.watch / "STOP").read_text(), "user")
        self.assertEqual((self.system.launched, self.system.calls), ([], []))

    def test_failed_release_restores_previous(self):
        self.deployer.deploy("fh-1")
        self.system.bad.add("commit-fh-2")
        with self.assertRaisesRegex(DeployError, "fh-1 is running again"):
            self.deployer.deploy("fh-2")
        self.assertEqual(self.system.launched[-1][0], "commit-fh-1")
        self.assertEqual(read_json(self.deployer.record_path)["current"], "fh-1")

    def test_live_worker_is_never_replaced(self):
        with run_lock(self.watch):
            with self.assertRaisesRegex(DeployError, "drain"):
                self.deployer.deploy("fh-1")
        self.assertEqual(self.system.launched, [])
        self.assertFalse((self.watch / "DRAIN").exists())

    def test_stop_during_drain_prevents_start(self):
        original = self.deployer.checkout

        def checkout(commit):
            original(commit)
            (self.watch / "STOP").touch()

        self.deployer.checkout = checkout
        with self.assertRaisesRegex(DeployError, "STOP"):
            self.deployer.deploy("fh-1")
        self.assertEqual(self.system.launched, [])


if __name__ == "__main__":
    unittest.main()
