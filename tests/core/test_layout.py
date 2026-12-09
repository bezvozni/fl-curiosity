"""The layout of src/ (ADR-0016): the shared collector and one package per site; run.py works
from any directory."""

import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from tests.paths import REPO_ROOT, SOURCE_ROOT, STATE_TESTS

ROOT = REPO_ROOT
PACKAGES = {"collector", "fiverr", "upwork", "freelancehunt"}


class LayoutTests(unittest.TestCase):
    def setUp(self):
        directory = STATE_TESTS
        directory.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=directory)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_src_holds_the_collector_and_one_package_per_site(self):
        found = {path.parent.name for path in SOURCE_ROOT.glob("*/__init__.py")}
        self.assertEqual(PACKAGES, found)
        for name in PACKAGES:
            spec = importlib.util.find_spec(name)
            self.assertEqual(SOURCE_ROOT / name, Path(spec.origin).resolve().parent)
        self.assertIsNone(importlib.util.find_spec("fl_curiosity"))
        self.assertIsNone(importlib.util.find_spec("parsing"))

    def test_native_cli_and_module_work_from_another_directory(self):
        for arguments in (
            ["--help"],
            ["--module", "upwork.collect", "--help"],
            # A scheduled launch of the single package before ADR-0016.
            ["--module", "fl_curiosity.runs.upwork_collect", "--help"],
        ):
            result = subprocess.run(
                [sys.executable, "-X", "utf8", "-B", str(ROOT / "run.py"), *arguments],
                cwd=self.root,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn("usage:", result.stdout)

    def test_module_outside_the_packages_is_rejected(self):
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "run.py"), "--module", "parsing.test_core"],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn("--module requires a module of collector", result.stderr)


if __name__ == "__main__":
    unittest.main()
