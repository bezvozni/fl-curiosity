"""Fiverr layers import only downward: runs -> shot -> fetch/parsing/db -> urls.

Technical machinery (pool, queue, HTTP session, pacing, downloads) lives in internals/.

The same template applies to every marketplace (docs/adr/0005-platform-code-layout.md).
"""

import ast
from pathlib import Path
import unittest

from fl_curiosity.tests.paths import REPO_ROOT

PACKAGE = "fl_curiosity.fiverr"
ROOT = REPO_ROOT / "fiverr"
NETWORK = ("fl_curiosity.transport", "fl_curiosity.network", "fl_curiosity.gateway")

# Layer -> package prefixes it must never import.
FORBIDDEN = {
    "urls": (PACKAGE + ".", "fl_curiosity.store", *NETWORK),
    "parsing": (
        PACKAGE + ".internals",
        PACKAGE + ".fetch",
        PACKAGE + ".db",
        PACKAGE + ".runs",
        PACKAGE + ".shot",
        PACKAGE + ".legacy",
        "fl_curiosity.store",
        *NETWORK,
    ),
    "fetch": (
        PACKAGE + ".internals",
        PACKAGE + ".db",
        PACKAGE + ".runs",
        PACKAGE + ".shot",
        PACKAGE + ".legacy",
        "fl_curiosity.store",
    ),
    "db": (
        PACKAGE + ".internals",
        PACKAGE + ".fetch",
        PACKAGE + ".parsing",
        PACKAGE + ".runs",
        PACKAGE + ".shot",
        PACKAGE + ".legacy",
        *NETWORK,
    ),
}
LEGACY_USERS = {"legacy"}
# Known debt: two compatibility entry points of the v6 observation store import upward lazily.
KNOWN_UPWARD = {
    "fiverr/db/observations.py -> fl_curiosity.fiverr.internals.gig",
    "fiverr/db/observations.py -> fl_curiosity.fiverr.internals.gig.build_rows",
    "fiverr/db/observations.py -> fl_curiosity.fiverr.internals.search",
    "fiverr/db/observations.py -> fl_curiosity.fiverr.internals.search.read_pages",
}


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
                    violations.append(f"{path.relative_to(REPO_ROOT).as_posix()} -> {target}")
        self.assertEqual([], [item for item in violations if item not in KNOWN_UPWARD])

    def test_only_known_modules_depend_on_legacy(self):
        users = set()
        for path in sorted(ROOT.rglob("*.py")):
            if any(target.startswith(PACKAGE + ".legacy") for target in imports(path)):
                users.add(layer(path))
        self.assertLessEqual(users, LEGACY_USERS)

    def test_every_url_pattern_lives_in_urls(self):
        for path in sorted(ROOT.rglob("*.py")):
            if layer(path) in ("urls", "legacy"):
                continue
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("_URL = re.compile", text, path.relative_to(REPO_ROOT))


if __name__ == "__main__":
    unittest.main()
