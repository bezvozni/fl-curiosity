"""Solved CAPTCHAs per UTC day, kept in a collector's folder as captcha-solves.json.

The gateway does not report a price; the morning report multiplies these counts by the
price of the service. A failed write only delays the count to the next solve: a page is
never lost because of it.
"""

import threading
import time
from pathlib import Path

from .artifacts import read_json, write_json

FILE = "captcha-solves.json"
_LOCK = threading.Lock()


def record(folder, number, now=None):
    if number <= 0:
        return
    path = Path(folder) / FILE
    day = time.strftime("%Y-%m-%d", time.gmtime(time.time() if now is None else now))
    with _LOCK:
        try:
            counts = read_json(path) if path.exists() else {}
            counts[day] = counts.get(day, 0) + number
            write_json(path, counts)
        except (OSError, ValueError):
            pass


def read(folder):
    path = Path(folder) / FILE
    try:
        return read_json(path) if path.exists() else {}
    except (OSError, ValueError):
        return {}
