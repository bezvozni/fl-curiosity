"""Centralized paths for tests, fixtures, and temporary test state."""

from pathlib import Path

TESTS_ROOT = Path(__file__).resolve().parent
REPO_ROOT = TESTS_ROOT.parent
FIXTURES = TESTS_ROOT / "fixtures"
CORE_FIXTURES = FIXTURES / "core"
FIVERR_FIXTURES = FIXTURES / "fiverr"
FREELANCEHUNT_FIXTURES = FIXTURES / "freelancehunt"
UPWORK_FIXTURES = FIXTURES / "upwork"
STATE_TESTS = REPO_ROOT / "state" / "tests"
