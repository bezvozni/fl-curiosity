"""Centralized runtime paths for fl-curiosity.

Service files (queues, raw captures, logs, downloads) stay under DATA_DIR,
overridable via FL_CURIOSITY_DATA_DIR. Result databases with the collected data
live in the earnings root, outside every checkout, overridable via
FL_CURIOSITY_RESULTS_DIR. A test version keeps both in its own folder outside
every working copy unless they are set (see instance.py).
"""

import os
from pathlib import Path

from . import instance

REPO_ROOT = Path(__file__).resolve().parent


def earnings_root(start=REPO_ROOT):
    """Return the nearest ancestor holding `headless`: the earnings root."""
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
DEV_TOOLS = DATA_DIR / "dev-tools"
TMP_DIR = DATA_DIR / "tmp"

RESULTS_DIR = Path(
    os.environ.get("FL_CURIOSITY_RESULTS_DIR")
    or (DATA_DIR if instance.is_test() else earnings_root())
).resolve()
SHARED_DB = RESULTS_DIR / "marketplaces.sqlite"
# Version 1, append-only records; kept for older releases and the one-off tools.
FREELANCEHUNT_DB = RESULTS_DIR / "freelancehunt.sqlite"
# Version 2, keyed by the site's ids; the watch collector writes here.
FREELANCEHUNT_V2_DB = RESULTS_DIR / "freelancehunt-v2.sqlite"
FREELANCEHUNT_V2_WATCH = FREELANCEHUNT_DATA / "v2"
# Upwork: the one database in the shared layout of results.py, with its queue
# (upwork/collect.py). The catalogue and API files belong to the offline tools.
UPWORK_DB = RESULTS_DIR / "upwork.sqlite"
UPWORK_CATALOGUE_DB = RESULTS_DIR / "upwork-catalogue.sqlite"
# Fiverr: the one database in the shared layout of results.py (tables, files, queue).
FIVERR_DB = RESULTS_DIR / "fiverr.sqlite"
# Downloaded files beside the databases, one folder per platform (Ars, 2026-12-06; issue #101).
DOWNLOADS_DIR = RESULTS_DIR / "downloads"
FIVERR_FILES = DOWNLOADS_DIR / "fiverr"
FREELANCEHUNT_API_DB = RESULTS_DIR / "freelancehunt-api.sqlite"
