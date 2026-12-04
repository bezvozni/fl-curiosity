"""Centralized runtime paths for fl-parsing.

Service files (queues, raw captures, logs, downloads) stay under DATA_DIR,
overridable via FL_PARSING_DATA_DIR. Result databases with the collected data
live in the earnings root, outside every checkout, overridable via
FL_PARSING_RESULTS_DIR.
"""

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent


def earnings_root(start=REPO_ROOT):
    """Return the nearest ancestor holding `headless`: the earnings root."""
    for folder in start.parents:
        if (folder / "headless").is_dir():
            return folder
    return start.parent


DATA_DIR = Path(os.environ.get("FL_PARSING_DATA_DIR") or (REPO_ROOT / "data")).resolve()
FIVERR_DATA = DATA_DIR / "fiverr"
FREELANCEHUNT_DATA = DATA_DIR / "freelancehunt"
UPWORK_DATA = DATA_DIR / "upwork"
DEV_TOOLS = DATA_DIR / "dev-tools"
TMP_DIR = DATA_DIR / "tmp"

RESULTS_DIR = Path(os.environ.get("FL_PARSING_RESULTS_DIR") or earnings_root()).resolve()
SHARED_DB = DATA_DIR / "marketplaces.sqlite"
# Version 1, append-only records; kept for older releases and the one-off tools.
FREELANCEHUNT_DB = RESULTS_DIR / "freelancehunt.sqlite"
# Version 2, keyed by the site's ids; the watch collector writes here.
FREELANCEHUNT_V2_DB = RESULTS_DIR / "freelancehunt-v2.sqlite"
FREELANCEHUNT_V2_WATCH = FREELANCEHUNT_DATA / "v2"
FREELANCEHUNT_API_DB = RESULTS_DIR / "freelancehunt-api.sqlite"
