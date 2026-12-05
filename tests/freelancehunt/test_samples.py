"""Every saved Freelancehunt page still parses to its expected result.

A sample is tests/fixtures/freelancehunt/samples/<name>.json: its kind, the raw page (a path
next to it) and the expected parse. New samples come from real captures through
``run.py --module fl_curiosity.runs.fh_replay --sample CAPTURE_ID NAME``. When a site change is
fixed on purpose, update the expected result with ``--refresh-samples`` there and review the
diff of the sample.
"""

import json
import unittest

from fl_curiosity.freelancehunt.kinds import BY_KIND
from fl_curiosity.freelancehunt.replay import SAMPLES, differences, normal


def samples():
    for path in sorted(SAMPLES.glob("*.json")):
        if not path.name.endswith(".raw.json"):
            yield path


class SampleTests(unittest.TestCase):
    def test_samples_exist_for_parsed_kinds(self):
        kinds = {json.loads(path.read_text(encoding="utf-8"))["kind"] for path in samples()}
        self.assertLessEqual({"project", "showcase"}, kinds)

    def test_every_sample_parses_as_expected(self):
        for path in samples():
            with self.subTest(sample=path.name):
                sample = json.loads(path.read_text(encoding="utf-8"))
                raw = json.loads((SAMPLES / sample["raw"]).read_text(encoding="utf-8"))
                parsed = normal(BY_KIND[sample["kind"]].parse(raw))
                self.assertEqual([], differences(sample["expected"], parsed))
                self.assertEqual(sample["expected"], parsed)


if __name__ == "__main__":
    unittest.main()
