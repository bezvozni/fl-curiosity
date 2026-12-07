"""Every registered entity of every platform fulfils the entity contract (kind.py).

One entity is one file <platform>/kinds/<kind>.py ending with ``KIND = Kind(...)`` and one
line in the registry ENTITIES. For each platform this test checks:

- every file in kinds/ is registered, under its own file name, and nothing else is;
- the row is the shared ``kind.Kind`` (Freelancehunt: its own row) with callable fields;
- every entity has at least one real saved page in tests/fixtures/<platform>/samples/,
  or stands in MISSING_SAMPLES with the reason; the list may only shrink;
- every sample: the URL is the entity's own (``kind_of``), the page parses into the
  expected result, ``complete`` answers, ``save`` writes it into a fresh database, and
  every URL it ``leads_to`` belongs to a registered entity.

Add a sample: ``run.py --module fl_curiosity.samples --platform P --add KIND NAME URL FILE``
or ``--from-incident INCIDENT.json NAME``; after an intended parser change ``--refresh``.
"""

import ast
import inspect
from pathlib import Path
import tempfile
import unittest

from fl_curiosity import kind as contract
from fl_curiosity import samples
from fl_curiosity.freelancehunt import kind as freelancehunt_kind
from fl_curiosity.freelancehunt import kinds as freelancehunt_kinds
from fl_curiosity.freelancehunt.replay import SAMPLES as FREELANCEHUNT_SAMPLES
from fl_curiosity.tests.paths import REPO_ROOT

PLATFORMS = ("fiverr", "upwork", "freelancehunt")

# Entities without a real saved page yet. Take the first one from a collection incident
# (samples --from-incident) and remove the line. A kind with a sample must not stay here.
MISSING_SAMPLES = {
    "fiverr": {
        "reviews": "the reviews API answer was never kept; tests build it by hand",
        "portfolio": "the portfolio API answer was never kept",
    },
    "upwork": {
        "job": "job pages are not stored since 2026-12-05; take one from an incident",
        "head": "the newest-jobs page parses as search (kinds/head.py reuses it); no own capture",
        "search": "the saved listing was a public category (now kinds/category.py); take a search page from an incident",
    },
    "freelancehunt": {
        "employer": "no saved employer capture in the repository",
        "freelancer": "no saved freelancer capture in the repository",
    },
}


def kind_files(platform):
    folder = REPO_ROOT / platform / "kinds"
    return {path.stem for path in folder.glob("*.py") if path.name != "__init__.py"}


def defines_kind(platform, name):
    """True when kinds/<name>.py assigns KIND at module level."""
    tree = ast.parse((REPO_ROOT / platform / "kinds" / f"{name}.py").read_text("utf-8"))
    return any(
        isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "KIND" for target in node.targets)
        for node in tree.body
    )


def arity(function):
    parameters = inspect.signature(function).parameters.values()
    return sum(1 for item in parameters if item.default is inspect.Parameter.empty)


class EntityContractTests(unittest.TestCase):
    def registry(self, platform):
        if platform == "freelancehunt":
            return freelancehunt_kinds
        return samples.registry(platform)

    def test_every_kind_file_is_one_registered_entity(self):
        for platform in PLATFORMS:
            kinds = self.registry(platform)
            names = [item.kind for item in kinds.ENTITIES]
            with self.subTest(platform=platform):
                self.assertEqual(len(names), len(set(names)), "an entity is registered twice")
                for name in kind_files(platform):
                    if defines_kind(platform, name):
                        self.assertIn(name, kinds.BY_KIND, f"kinds/{name}.py is not registered")
                for name in names:
                    self.assertIn(name, kind_files(platform), f"{name}: no kinds/{name}.py")
                    module = getattr(kinds, name)
                    self.assertIs(module.KIND, kinds.BY_KIND[name], f"kinds/{name}.py")

    def test_rows_follow_the_contract(self):
        for platform in PLATFORMS:
            for item in self.registry(platform).ENTITIES:
                with self.subTest(platform=platform, kind=item.kind):
                    if platform == "freelancehunt":
                        self.assertIsInstance(item, freelancehunt_kind.Kind)
                        self.assertEqual(1, arity(item.parse))
                        self.assertTrue(callable(item.shot))
                    else:
                        self.assertIsInstance(item, contract.Kind)
                        self.assertIn(item.task, ("listing", "detail"))
                        self.assertEqual(1, arity(item.matches))
                        self.assertEqual(2, arity(item.parse))
                        self.assertEqual(3, arity(item.save))
                    self.assertEqual(1, arity(item.leads_to))
                    self.assertEqual(1, arity(item.complete))

    def sampled(self, platform):
        if platform == "freelancehunt":
            import json

            return {
                json.loads(path.read_text(encoding="utf-8"))["kind"]
                for path in Path(FREELANCEHUNT_SAMPLES).glob("*.json")
                if not path.name.endswith(".raw.json")
            }
        return {sample["kind"] for _, sample in samples.load(platform)}

    def test_every_entity_has_a_sample_or_a_reason(self):
        for platform in PLATFORMS:
            sampled = self.sampled(platform)
            missing = MISSING_SAMPLES[platform]
            with self.subTest(platform=platform):
                for name in self.registry(platform).BY_KIND:
                    self.assertTrue(
                        name in sampled or name in missing,
                        f"{platform} {name}: add a sample (fl_curiosity.samples --add)",
                    )
                self.assertFalse(
                    sampled & set(missing),
                    "these have samples now: remove them from MISSING_SAMPLES",
                )
                self.assertLessEqual(set(missing), set(self.registry(platform).BY_KIND))

    def test_samples_parse_save_and_lead_to_known_entities(self):
        for platform in samples.PLATFORMS:
            kinds = samples.registry(platform)
            database_module = __import__(
                f"fl_curiosity.{platform}.db.core", fromlist=["prepare", "transaction"]
            )
            for path, sample in samples.load(platform):
                with self.subTest(sample=f"{platform}/{path.name}"):
                    item = kinds.BY_KIND[sample["kind"]]
                    self.assertTrue(path.name.startswith(item.kind + "-"), "name: <kind>-<name>")
                    self.assertIs(item, kinds.kind_of(sample["url"], item.task))
                    body = samples.body_of(sample)
                    now = samples.outcome(item, body, sample["url"])
                    self.assertEqual([], samples.differences(sample["expected"], now))
                    self.assertEqual(sample["expected"], now)
                    if "parse_error" in now:
                        continue
                    data = item.parse(body, sample["url"])
                    self.assertIsInstance(item.complete(data), bool)
                    for url in item.leads_to(data):
                        self.assertIsNotNone(kinds.kind_of(url), f"leads to unknown {url}")
                    with tempfile.TemporaryDirectory() as folder:
                        database = Path(folder) / "sample.sqlite"
                        database_module.prepare(database)
                        with database_module.transaction(database) as db:
                            receipt = item.save(db, data, "2026-12-05T00:00:00+00:00")
                    self.assertIsInstance(receipt, dict)


if __name__ == "__main__":
    unittest.main()
