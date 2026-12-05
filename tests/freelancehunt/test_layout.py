"""Freelancehunt layout: one module per kind of page, shared parts below it.

kinds/<kind>.py holds request, parse, shot, save SQL and plan of one page; it never reaches
the network, the queue or legacy code directly. db/, reviews.py and urls.py are shared by
the kinds. Machinery (pool, queue, HTTP session, pacing, deploy) lives in internals/.

The same template applies to every marketplace (docs/adr/0006-layout-for-editing.md).
"""

import ast
import importlib
import unittest

from fl_curiosity.tests.paths import REPO_ROOT

PACKAGE = "fl_curiosity.freelancehunt"
ROOT = REPO_ROOT / "freelancehunt"
NETWORK = ("fl_curiosity.transport", "fl_curiosity.network", "fl_curiosity.gateway")
MACHINERY = tuple(
    f"{PACKAGE}.internals.{name}"
    for name in ("pool", "async_pool", "jobs", "watch", "supervise", "http", "deploy", "polite")
)

# Layer -> package prefixes it must never import.
FORBIDDEN = {
    "urls": (PACKAGE + ".", "fl_curiosity.store", *NETWORK),
    "reviews": (PACKAGE + ".", "fl_curiosity.store", *NETWORK),
    "kind": (PACKAGE + ".", "fl_curiosity.store", *NETWORK),
    "kinds": (PACKAGE + ".legacy", "fl_curiosity.store", *NETWORK, *MACHINERY),
    "db": (PACKAGE + ".internals", PACKAGE + ".kinds", PACKAGE + ".legacy", *NETWORK),
}
# Known debt: internals/pool.py still opens historical browser pages and category listings.
LEGACY_USERS = {"internals", "__main__", "legacy"}


def module_name(path):
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join([PACKAGE, *parts])


def imports(path):
    name = module_name(path)
    base = name.split(".") if path.name == "__init__.py" else name.split(".")[:-1]
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parent = base[: len(base) - node.level + 1]
                target = ".".join(parent + ([node.module] if node.module else []))
            else:
                target = node.module
            yield target
            yield from (f"{target}.{alias.name}" for alias in node.names)


def layer(path):
    parts = path.relative_to(ROOT).with_suffix("").parts
    return parts[0]


class LayoutTests(unittest.TestCase):
    def test_layers_import_only_downward(self):
        violations = []
        for path in sorted(ROOT.rglob("*.py")):
            forbidden = FORBIDDEN.get(layer(path))
            for target in imports(path) if forbidden else ():
                if target.startswith(forbidden) or target + "." in forbidden:
                    violations.append(f"{path.relative_to(REPO_ROOT)} -> {target}")
        self.assertEqual([], violations)

    def test_only_known_modules_depend_on_legacy(self):
        users = set()
        for path in sorted(ROOT.rglob("*.py")):
            if any(target.startswith(PACKAGE + ".legacy") for target in imports(path)):
                users.add(layer(path))
        self.assertLessEqual(users, LEGACY_USERS)

    def test_every_kind_module_is_registered(self):
        kinds = importlib.import_module(PACKAGE + ".kinds")
        for path in sorted((ROOT / "kinds").glob("*.py")):
            if path.stem == "__init__":
                continue
            module = importlib.import_module(f"{PACKAGE}.kinds.{path.stem}")
            self.assertEqual(path.stem, module.KIND.kind)
            self.assertIs(module.KIND, kinds.BY_KIND[path.stem])

    def test_every_url_pattern_lives_in_urls(self):
        for path in sorted(ROOT.rglob("*.py")):
            if layer(path) in ("urls", "legacy"):
                continue
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("_URL = re.compile", text, path.relative_to(REPO_ROOT))


if __name__ == "__main__":
    unittest.main()
