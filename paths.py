"""Centralized runtime data paths for fl-parsing.

Override the root data directory via FL_PARSING_DATA_DIR if needed.
"""

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("FL_PARSING_DATA_DIR") or (REPO_ROOT / "data")).resolve()
FIVERR_DATA = DATA_DIR / "fiverr"
FREELANCEHUNT_DATA = DATA_DIR / "freelancehunt"
UPWORK_DATA = DATA_DIR / "upwork"
SHARED_DB = DATA_DIR / "marketplaces.sqlite"
DEV_TOOLS = DATA_DIR / "dev-tools"
TMP_DIR = DATA_DIR / "tmp"
