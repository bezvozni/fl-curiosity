"""Shared JSON file IO (read, atomic write); no network or database access."""

import json
import os
from pathlib import Path
import sys
import time
import uuid


def read_json(path):
    return (
        json.loads(sys.stdin.read())
        if str(path) == "-"
        else json.loads(Path(path).read_text(encoding="utf-8-sig"))
    )


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the temporary basename short: appending a UUID to an identified gig
    # filename can exceed Windows MAX_PATH even when the final path fits.
    # Directory readers must never mistake an unpublished file for a JSON result.
    temp = path.with_name(".tmp-" + uuid.uuid4().hex)
    try:
        with temp.open("x", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        # A short-lived Windows reader can deny DELETE sharing on the old file.
        # Retry publication of the same complete temporary file, never the work
        # that produced it. Persistent and unrelated errors still reach callers.
        delays = (0.01, 0.02, 0.04, 0.08, 0.16)
        for attempt in range(len(delays) + 1):
            try:
                temp.replace(path)
                break
            except OSError as error:
                if getattr(error, "winerror", None) not in (5, 32, 33) or attempt == len(delays):
                    raise
                time.sleep(delays[attempt])
    finally:
        if temp.exists():
            temp.unlink()
