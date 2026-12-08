"""Debug files of what went wrong: a page (with its body) or the machinery around it.

incidents/<time>-<hash>.json (+ .body.gz) is what an agent or a developer needs to fix a
parser; samples.py --from-incident turns one into a test sample. Writing one never stops the
work.
"""

import gzip
import hashlib
from pathlib import Path
import traceback

from ..artifacts import write_json
from ..storage import GONE_STATUSES, given_up, utc

INCIDENTS = "incidents"


def incident(
    directory, task, error, status, body, headers, attempts, effective_url=None, final=None
):
    """incidents/<time>-<hash>.json (+ .body.gz): what an agent needs to debug the page.

    The same format samples.py --from-incident reads. A failed write never stops the work.
    """
    now = utc()
    name = (
        now.strftime("%Y%m%dT%H%M%S%fZ")
        + "-"
        + hashlib.sha256(task["url"].encode()).hexdigest()[:12]
    )
    folder = Path(directory) / INCIDENTS
    record = {
        "recorded_at": now.isoformat(),
        "url": task["url"],
        "effective_url": effective_url,
        "kind": task["kind"],
        "attempt": attempts,
        "given_up": (
            status not in GONE_STATUSES and given_up(attempts) if final is None else final
        ),
        "error": error,
        "http_status": status or None,
        "headers": {str(k): str(v) for k, v in (headers or {}).items()},
        "body_file": None,
        "body_bytes": len(body) if body else None,
    }
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if body:
            record["body_file"] = name + ".body.gz"
            (folder / record["body_file"]).write_bytes(gzip.compress(body))
        write_json(folder / (name + ".json"), record)
    except (OSError, TypeError, ValueError):
        pass


def trouble(directory, where, error):
    """incidents/<time>-<where>.json for an error outside one page (queue, crash)."""
    now = utc()
    record = {
        "recorded_at": now.isoformat(),
        "where": where,
        "error": type(error).__name__ + ": " + str(error),
        "traceback": "".join(traceback.format_exception(error)[-12:]),
    }
    try:
        folder = Path(directory) / INCIDENTS
        folder.mkdir(parents=True, exist_ok=True)
        write_json(folder / (now.strftime("%Y%m%dT%H%M%S%fZ") + "-" + where + ".json"), record)
    except (OSError, TypeError, ValueError):
        pass
