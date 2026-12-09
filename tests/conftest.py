"""Test session setup: temporary folders inside the checkout and the database guard.

Environment is set before any collector or site module is imported, so tests never open the
real result databases (paths.RESULTS_DIR) and every test's database is its own.
"""

import os
from pathlib import Path
import tempfile

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TEMPORARY = REPO_ROOT / "data" / "tmp" / "tests"
TEMPORARY.mkdir(parents=True, exist_ok=True)
tempfile.tempdir = str(TEMPORARY)
os.environ["TMPDIR"] = str(TEMPORARY)
os.environ["FL_CURIOSITY_RESULTS_DIR"] = str(TEMPORARY / "results")

from collector.paths import TMP_DIR  # noqa: E402
from tests.database_guard import DatabaseGuard  # noqa: E402

GUARD = DatabaseGuard([TEMPORARY, TMP_DIR, tempfile.gettempdir()])
GUARD.install()


@pytest.fixture(autouse=True)
def own_databases(request):
    """Each test may open only databases no other test opened."""
    GUARD.current = request.node.nodeid
    yield
    GUARD.current = None
