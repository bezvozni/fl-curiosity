"""Freelancehunt deploy: drain, switch, verify, roll back; the user's STOP is untouched."""

from pathlib import Path
import tempfile
import unittest

from fl_curiosity.artifacts import read_json, run_lock, write_json
from fl_curiosity.freelancehunt.internals.deploy import (
    DeployError,
    Deployer,
    environment,
    module,
    package,
)
from fl_curiosity.freelancehunt.internals.fresh_databases import create


class FakeSystem:
    def __init__(self, test):
        self.test, self.clock, self.bad, self.head = test, 1000.0, set(), None
        self.launched, self.calls = [], []
        self.passes, self.test_data, self.layouts = True, [], []

    def git(self, *args, cwd=None):
        self.calls.append(args)
        if args[0] == "rev-parse":
            return "commit-" + args[2].split("^")[0]
        if args[0] == "worktree" and args[1] == "add":
            if Path(args[3]).name == "prod":
                Path(args[3]).mkdir()
            self.head = args[4]
        if args[0] == "checkout":
            self.head = args[3]
        return ""

    def check(self, checkout, data):
        self.test.assertEqual(list(data.iterdir()), [])
        create(data / "freelancehunt", data / "freelancehunt.sqlite")
        self.test_data.append(data)
        return self.passes

    def launch(self, prod, data, layout, workers, solve):
        watch = Path(layout["folder"])
        self.test.assertFalse((watch / "DRAIN").exists())
        self.launched.append((self.head, workers, solve))
        self.layouts.append(layout)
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
        self.results = root / "results"
        self.deployer = Deployer(
            self.system, root / "prod", root / "data", self.results / "freelancehunt.sqlite"
        )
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
        self.assertEqual((record["previous"], record["current"]), ("fh-2", "fh-1"))
        self.assertEqual(set(record["layouts"]), {"fh-1", "fh-2"})

    def test_new_layout_drains_the_old_folder_and_rollback_reopens_it(self):
        self.deployer.deploy("fh-1")
        old = self.deployer.default_layout()
        new = {"folder": str(self.watch.parent / "v2"), "database": str(self.results / "v2.sqlite")}
        drained = []
        original = self.deployer.checkout

        def checkout(commit):
            drained.append(Path(old["folder"], "DRAIN").exists())
            original(commit)

        self.deployer.checkout = checkout
        self.deployer.deploy("fh-2", layout=new)
        self.assertEqual(drained, [True])
        self.assertEqual(self.system.layouts[-1], new)
        self.deployer.rollback()
        self.assertEqual(self.system.layouts[-1], old)
        self.deployer.deploy("fh-2")
        self.assertEqual(self.system.layouts[-1], new)

    def test_old_release_record_without_layouts_uses_the_default(self):
        write_json(self.deployer.record_path, {"previous": "fh-0", "current": "fh-1"})
        self.deployer.deploy("fh-2")
        layouts = read_json(self.deployer.record_path)["layouts"]
        self.assertEqual(layouts["fh-1"], self.deployer.default_layout())
        self.assertEqual(self.system.layouts[-1]["database"], str(self.deployer.database))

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

    def test_each_test_gets_new_databases(self):
        live = self.deployer.database
        live.parent.mkdir(parents=True)
        live.write_bytes(b"live")
        self.deployer.test("a")
        self.deployer.cut("a")
        self.assertEqual(len(set(self.system.test_data)), 2)
        self.assertFalse(any(path.exists() for path in self.system.test_data))
        self.assertEqual(live.read_bytes(), b"live")

    def test_failed_test_keeps_databases_and_is_not_tagged(self):
        self.system.passes = False
        with self.assertRaisesRegex(DeployError, "data kept"):
            self.deployer.cut("a")
        kept = self.system.test_data[0] / "freelancehunt"
        self.assertTrue((kept / "watch" / "queue.sqlite").exists())
        self.assertFalse(any(call[:2] == ("tag", "-a") for call in self.system.calls))

    def test_existing_databases_are_never_reused(self):
        with self.assertRaises(FileExistsError):
            create(self.deployer.data / "freelancehunt", self.results / "new.sqlite")
        self.results.mkdir()
        self.deployer.database.write_bytes(b"live")
        with self.assertRaises(FileExistsError):
            create(self.deployer.data / "new", self.deployer.database)

    def test_releases_from_before_the_rename_start_under_their_package(self):
        checkout = self.results.parent / "checkout"
        checkout.mkdir()
        self.assertEqual("fl_curiosity", package(checkout))
        (checkout / "run.py").write_text('spec("fl_parsing")', encoding="utf-8")
        self.assertEqual("fl_parsing", package(checkout))
        (checkout / "run.py").write_text('spec("fl_curiosity")', encoding="utf-8")
        self.assertEqual("fl_curiosity", package(checkout))
        variables = environment("D", "R")
        self.assertEqual("D", variables["FL_PARSING_DATA_DIR"])
        self.assertEqual("R", variables["FL_CURIOSITY_RESULTS_DIR"])
        self.assertEqual("main", variables["FL_CURIOSITY_ROLE"])
        test = environment("D", "D", "deploy-1a2b")
        self.assertEqual(
            ("test", "deploy-1a2b"), (test["FL_CURIOSITY_ROLE"], test["FL_CURIOSITY_INSTANCE"])
        )

    def test_releases_from_before_the_layout_change_start_their_root_modules(self):
        checkout = self.results.parent / "checkout"
        checkout.mkdir()
        (checkout / "run.py").write_text('spec("fl_curiosity")', encoding="utf-8")
        self.assertEqual("fl_curiosity.freelancehunt.supervise", module(checkout, "supervise"))
        self.assertEqual(
            "fl_curiosity.freelancehunt.fresh_databases", module(checkout, "fresh_databases")
        )
        for path in ("runs/fh_collect.py", "freelancehunt/internals/fresh_databases.py"):
            (checkout / path).parent.mkdir(parents=True, exist_ok=True)
            (checkout / path).write_text("", encoding="utf-8")
        self.assertEqual("fl_curiosity.runs.fh_collect", module(checkout, "supervise"))
        self.assertEqual(
            "fl_curiosity.freelancehunt.internals.fresh_databases",
            module(checkout, "fresh_databases"),
        )


if __name__ == "__main__":
    unittest.main()
