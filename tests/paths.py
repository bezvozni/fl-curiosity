"""Centralized paths for tests, fixtures, and temporary test state."""

from pathlib import Path

from fl_curiosity.paths import PACKAGE_ROOT, REPO_ROOT, TMP_DIR

TESTS_ROOT = Path(__file__).resolve().parent
FIXTURES = TESTS_ROOT / "fixtures"
CORE_FIXTURES = FIXTURES / "core"
FIVERR_FIXTURES = FIXTURES / "fiverr"
FREELANCEHUNT_FIXTURES = FIXTURES / "freelancehunt"
UPWORK_FIXTURES = FIXTURES / "upwork"
STATE_TESTS = TMP_DIR / "tests"

__all__ = (
    "PACKAGE_ROOT",
    "REPO_ROOT",
    "FIXTURES",
    "CORE_FIXTURES",
    "FIVERR_FIXTURES",
    "FREELANCEHUNT_FIXTURES",
    "UPWORK_FIXTURES",
    "STATE_TESTS",
)
