"""replay re-parses archived raw pages and reports same, changed and failed captures."""

import json
from pathlib import Path
import tempfile
import unittest

from fl_curiosity.artifacts import write_json
from fl_curiosity.freelancehunt import replay
from fl_curiosity.freelancehunt.kinds import BY_KIND
from fl_curiosity.tests.paths import FREELANCEHUNT_FIXTURES


class ReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        raw_path = FREELANCEHUNT_FIXTURES / "data/portfolio-youtube-raw.json"
        self.raw = json.loads(raw_path.read_text(encoding="utf-8"))
        write_json(self.folder / "raw/a.json", self.raw)
        self.data = replay.normal(BY_KIND["showcase"].parse(self.raw))

    def capture(self, task_id, data, raw_paths=("raw/a.json",), kind="showcase"):
        capture = {"kind": kind, "data": data, "raw_paths": list(raw_paths)}
        write_json(self.folder / "captures" / f"{task_id}.json", capture)

    def test_same_changed_failed_and_missing_raw(self):
        self.capture(1, {**self.data, "downloads": [{"url": "x"}]})
        self.capture(2, {**self.data, "title": "Old title", "gone": 1})
        self.capture(3, self.data, raw_paths=())
        write_json(self.folder / "raw/broken.json", {"url": "https://freelancehunt.com/"})
        self.capture(4, self.data, raw_paths=("raw/broken.json",))
        result = replay.replay(self.folder)
        self.assertEqual(
            {
                "showcase: changed": 1,
                "showcase: failed": 1,
                "showcase: no raw": 1,
                "showcase: same": 1,
            },
            result["totals"],
        )
        self.assertEqual(["gone: missing now", "title"], result["changed"][0]["paths"])
        self.assertEqual("4", result["failed"][0]["capture"])

    def test_sample_from_capture_then_refresh(self):
        self.capture(7, self.data)
        samples = self.folder / "samples"
        path = replay.save_sample(self.folder, "7", "work", samples=samples)
        sample = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(("showcase", "work.raw.json"), (sample["kind"], sample["raw"]))
        self.assertEqual(self.data, sample["expected"])
        write_json(path, {**sample, "expected": {**self.data, "title": "stale"}})
        changed = replay.refresh_samples(samples)
        self.assertEqual([{"sample": "work.json", "paths": ["title"]}], changed)
        self.assertEqual([], replay.refresh_samples(samples))


if __name__ == "__main__":
    unittest.main()
