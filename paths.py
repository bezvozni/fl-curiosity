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
# Upwork: orders.sqlite also holds the queue of the orders collector.
UPWORK_ORDERS_DB = RESULTS_DIR / "upwork-orders.sqlite"
UPWORK_DETAILS_DB = RESULTS_DIR / "upwork-project-details.sqlite"
UPWORK_CATALOGUE_DB = RESULTS_DIR / "upwork-catalogue.sqlite"
UPWORK_API_DB = RESULTS_DIR / "upwork-api.sqlite"
UPWORK_V2_DB = RESULTS_DIR / "upwork-v2.sqlite"
# Fiverr: the catalogue collection's results; its queue stays in the collection folder.
FIVERR_DB = RESULTS_DIR / "fiverr.sqlite"
FIVERR_CATALOGUE_DB = RESULTS_DIR / "fiverr-catalogue.sqlite"
# Version 7, keyed by the site's ids with snapshot journals; built from scratch.
FIVERR_V7_DB = RESULTS_DIR / "fiverr-v7.sqlite"
FREELANCEHUNT_API_DB = RESULTS_DIR / "freelancehunt-api.sqlite"
