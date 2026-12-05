"""Main and test versions: identity, data folders and databases that never cross over."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from fl_curiosity import instance
from fl_curiosity.freelancehunt.db import core as save
from fl_curiosity.store import Store


def environment(**values):
    clean = {key: value for key, value in os.environ.items() if not key.startswith("FL_CURIOSITY_")}
    clean.update(values)
    return mock.patch.dict(os.environ, clean, clear=True)


def test_version(name="probe"):
    return environment(FL_CURIOSITY_ROLE="test", FL_CURIOSITY_INSTANCE=name)


class InstanceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_main_is_default_and_test_needs_a_name(self):
        with environment():
            self.assertEqual(("main", "main"), (instance.role(), instance.name()))
            self.assertEqual(self.root / "data", instance.default_data_dir(self.root))
        with environment(FL_CURIOSITY_ROLE="test"):
            with self.assertRaises(instance.InstanceError):
                instance.name()
        with environment(
            FL_CURIOSITY_ROLE="test",
            FL_CURIOSITY_INSTANCE="fh-order",
            FL_CURIOSITY_TEST_HOME=str(self.root / "tests"),
        ):
            self.assertEqual(self.root / "tests/fh-order", instance.default_data_dir(self.root))

    def test_test_version_refuses_main_and_unmarked_data(self):
        main = self.root / "main"
        with environment():
            instance.bind(self.root, main, argv=["collect"])
        self.assertEqual("main", json.loads((main / "instance.json").read_text())["role"])
        with test_version():
            with self.assertRaisesRegex(instance.InstanceError, "main version"):
                instance.bind(self.root, main)
            old = self.root / "old"
            (old / "fiverr").mkdir(parents=True)
            with self.assertRaisesRegex(instance.InstanceError, "unmarked data"):
                instance.bind(self.root, old)
            instance.bind(self.root, self.root / "probe")
        with test_version("other"):
            with self.assertRaisesRegex(instance.InstanceError, "probe"):
                instance.bind(self.root, self.root / "probe")
        with environment():
            with self.assertRaisesRegex(instance.InstanceError, "test version"):
                instance.bind(self.root, self.root / "probe")

    def test_test_version_refuses_the_earnings_root_for_results(self):
        earnings = self.root / "earnings"
        earnings.mkdir()
        (earnings / "freelancehunt-v2.sqlite").write_bytes(b"")
        with test_version():
            with self.assertRaisesRegex(instance.InstanceError, "unmarked data"):
                instance.bind(self.root, self.root / "probe", earnings)
            instance.bind(self.root, self.root / "probe", self.root / "probe-results")
        self.assertEqual("test", instance.read_marker(self.root / "probe-results")["role"])

    def test_main_marks_only_its_data_folder(self):
        with environment():
            instance.bind(self.root, self.root / "data", self.root / "earnings")
        self.assertIsNone(instance.read_marker(self.root / "earnings"))
        self.assertEqual("main", instance.read_marker(self.root / "data")["role"])

    def test_databases_refuse_the_other_version(self):
        with environment():
            instance.bind(self.root, self.root / "main")
            Store(self.root / "main/marketplaces.sqlite").close()
            save.prepare(self.root / "main/freelancehunt-v2.sqlite")
        with test_version():
            with self.assertRaisesRegex(instance.InstanceError, "main version"):
                Store(self.root / "main/marketplaces.sqlite")
            with self.assertRaisesRegex(instance.InstanceError, "main version"):
                save.prepare(self.root / "main/freelancehunt-v2.sqlite")
            instance.bind(self.root, self.root / "probe")
            Store(self.root / "probe/marketplaces.sqlite").close()
            save.prepare(self.root / "probe/freelancehunt-v2.sqlite")

    def test_launch_is_recorded_and_children_inherit_it(self):
        data = self.root / "probe"
        with test_version():
            first = instance.bind(self.root, data, argv=["collect", "freelancehunt"])
            child = instance.bind(self.root, data, argv=["child"])
            self.assertEqual(f"test/probe/{first['launch_id']}", instance.tag())
        lines = [json.loads(line) for line in (data / "instances.jsonl").read_text().splitlines()]
        self.assertEqual([False, True], [line["child_of_launch"] for line in lines])
        self.assertEqual(first["launch_id"], child["launch_id"])
        self.assertEqual({"test"}, {line["role"] for line in lines})
        self.assertIn("commit", lines[0])


if __name__ == "__main__":
    unittest.main()
