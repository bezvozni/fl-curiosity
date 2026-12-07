"""Native launcher: one package, run from any directory."""

import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from fl_curiosity.tests.paths import REPO_ROOT, STATE_TESTS

ROOT = REPO_ROOT


class LayoutTests(unittest.TestCase):
    def setUp(self):
        directory = STATE_TESTS
        directory.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=directory)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_single_package_has_no_old_import_or_filesystem_entry(self):
        import fl_curiosity

        self.assertEqual(ROOT, Path(fl_curiosity.__file__).resolve().parent)
        self.assertIsNone(importlib.util.find_spec("parsing"))
        self.assertFalse((ROOT.parent / "parsing").exists())
        self.assertFalse((ROOT.parent / "parsing.py").exists())

    def test_native_cli_and_module_work_from_another_directory(self):
        for arguments in (["--help"], ["--module", "fl_curiosity.upwork.collect", "--help"]):
            result = subprocess.run(
                [sys.executable, "-X", "utf8", "-B", str(ROOT / "run.py"), *arguments],
                cwd=self.root,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn("usage:", result.stdout)

    def test_old_module_argument_is_rejected(self):
        result = subprocess.run(
            [sys.executable, "-B", str(ROOT / "run.py"), "--module", "parsing.test_core"],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertNotEqual(0, result.returncode)
        self.assertIn("requires a fl_curiosity module", result.stderr)


if __name__ == "__main__":
    unittest.main()
