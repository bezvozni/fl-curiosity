"""The README badges state facts of the repository; keep them true."""

import re
import unittest

from tests.paths import REPO_ROOT


class ReadmeBadgeTests(unittest.TestCase):
    def test_adr_badge_counts_the_decisions(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        badge = re.search(r"img\.shields\.io/badge/ADRs-(\d+)-", readme)
        self.assertIsNotNone(badge, "README has no ADR badge")
        decisions = [
            path
            for path in (REPO_ROOT / "docs" / "adr").glob("[0-9][0-9][0-9][0-9]-*.md")
            if not path.name.startswith("0000-")
        ]
        self.assertEqual(len(decisions), int(badge.group(1)), "update the ADR badge in README")

    def test_ci_badge_names_an_existing_workflow(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        for workflow in re.findall(r"actions/workflows/([\w.-]+)/badge\.svg", readme):
            self.assertTrue((REPO_ROOT / ".github" / "workflows" / workflow).is_file(), workflow)
