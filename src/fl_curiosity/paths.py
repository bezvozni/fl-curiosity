"""Centralized runtime paths for fl-curiosity.

Service files (incidents, heartbeat, logs) stay under DATA_DIR, overridable via
FL_CURIOSITY_DATA_DIR. Result databases with the collected data and the downloaded files live
in the workspace root, outside every checkout, overridable via FL_CURIOSITY_RESULTS_DIR. A test version keeps both in its own folder outside
every working copy unless they are set (see instance.py).
"""

import os
from pathlib import Path

from . import instance

PACKAGE_ROOT = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_ROOT.parents[1]  # src/fl_curiosity -> the checkout


def workspace_root(start=REPO_ROOT):
    """The nearest ancestor holding a ``headless`` folder of checkouts, else the checkout's parent."""
    for folder in start.parents:
        if (folder / "headless").is_dir():
            return folder
    return start.parent


DATA_DIR = Path(
    os.environ.get("FL_CURIOSITY_DATA_DIR") or instance.default_data_dir(REPO_ROOT)
).resolve()
FIVERR_DATA = DATA_DIR / "fiverr"
FREELANCEHUNT_DATA = DATA_DIR / "freelancehunt"
UPWORK_DATA = DATA_DIR / "upwork"
TMP_DIR = DATA_DIR / "tmp"

RESULTS_DIR = Path(
    os.environ.get("FL_CURIOSITY_RESULTS_DIR")
    or (DATA_DIR if instance.is_test() else workspace_root())
).resolve()
# Freelancehunt: the one database in the shared layout of storage (freelancehunt/collect.py).
FREELANCEHUNT_DB = RESULTS_DIR / "freelancehunt.sqlite"
# Upwork: the one database in the shared layout of storage, with its queue (upwork/collect.py).
UPWORK_DB = RESULTS_DIR / "upwork.sqlite"
# Fiverr: the one database in the shared layout of storage (tables, files, queue).
FIVERR_DB = RESULTS_DIR / "fiverr.sqlite"
# Downloaded files beside the databases, one folder per platform (issue #101).
DOWNLOADS_DIR = RESULTS_DIR / "downloads"
FIVERR_FILES = DOWNLOADS_DIR / "fiverr"
FREELANCEHUNT_FILES = DOWNLOADS_DIR / "freelancehunt"
