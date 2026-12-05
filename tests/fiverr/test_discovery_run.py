"""A runs scenario dispatches exactly one explicit SDK operation."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from fl_curiosity.fiverr.shot import FiverrDiscovery
from fl_curiosity.fiverr.internals.discover import run

ROOT = Path(__file__).resolve().parents[2]


class Runs(unittest.TestCase):
    def test_external_run_is_offline_json_in_json_out(self):
        sdk = FiverrDiscovery(fetch=lambda _: self.fail("unexpected network"))
        value = run(
            {"method": "external", "items": ["https://www.fiverr.com/editor/video"]}, sdk=sdk
        )
        self.assertEqual("external", value["source"])
        self.assertEqual("https://www.fiverr.com/editor/video", value["gigs"][0]["url"])
        self.assertEqual(value, json.loads(json.dumps(value)))

    def test_unknown_method_does_not_dispatch(self):
        for value in ({"method": "everything"}, [], None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                run(value)

    def test_cli_works_from_another_directory_without_db_or_gateway(self):
        folder = ROOT / "data/tests"
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=folder) as temporary:
            directory = Path(temporary)
            source, target = directory / "input.json", directory / "result.json"
            source.write_text(
                json.dumps(
                    {"method": "external", "items": ["https://www.fiverr.com/editor/video"]}
                ),
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    "-B",
                    str(ROOT / "run.py"),
                    "--module",
                    "fl_curiosity.runs.fiverr_discover",
                    "--input",
                    str(source),
                    "--output",
                    str(target),
                ],
                cwd=directory,
                capture_output=True,
                text=True,
                timeout=20,
            )
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(str(target), result.stdout.strip())
            self.assertEqual(1, len(json.loads(target.read_text(encoding="utf-8"))["gigs"]))
            self.assertEqual({"input.json", "result.json"}, {p.name for p in directory.iterdir()})


if __name__ == "__main__":
    unittest.main()
