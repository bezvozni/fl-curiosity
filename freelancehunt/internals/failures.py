"""Classify a failed request for reports; every failure retries on the queue's one rule."""

import json
import re
import sqlite3
import traceback
from hashlib import sha256
from pathlib import Path
from urllib.error import URLError

from curl_cffi.requests.exceptions import RequestException

from ...model import BlockedError
from ...transport import LEASE_OUTCOME_UNKNOWN, HTTPFailure, HubMaintenance


class StopRequested(Exception):
    pass


class RouteCoolingDown(HubMaintenance):
    pass


class ReleaseUnknown(HTTPFailure):
    def __init__(self):
        super().__init__("watch_release_unknown")


def failure_info(error, folder, attempts=1):
    """Persist a fixed classification, never a network exception's secret text."""
    status = getattr(error, "status_code", None) or None
    result = {
        "reason": "watch_schema",
        "http_status": status,
        "retry_after": None,
    }
    if isinstance(error, StopRequested):
        result["reason"] = "watch_stopped"
    elif isinstance(error, HubMaintenance):
        result.update(reason="watch_maintenance", retry_after=30)
        # Only fixed codes are kept; other text could carry private details.
        detail = "route_cooldown" if isinstance(error, RouteCoolingDown) else error.detail
        # A code like "ERROR_X: detail" names its cause before the first colon.
        code = detail.split(":")[0].strip() if isinstance(detail, str) else ""
        known = re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,79}", code)
        if known and "//" not in detail:
            result["maintenance_cause"] = code
        else:
            result["maintenance_cause"] = "unknown_" + type(error).__name__
    elif isinstance(error, BlockedError):
        result.update(reason="watch_access")
    elif isinstance(error, HTTPFailure):
        if isinstance(error, ReleaseUnknown):
            result.update(reason="watch_release_unknown")
        elif str(error) == LEASE_OUTCOME_UNKNOWN:
            result.update(reason="watch_acquire_unknown")
        elif str(error) in ("Browser challenge", "HTTP 401", "HTTP 403"):
            # "Browser challenge": the gateway could not pass it; the page is retried later.
            result.update(reason="watch_access")
        elif status == 429:
            result.update(reason="watch_rate_limit")
        elif status is not None and status >= 500:
            result.update(reason="watch_network")
        elif status is None and not error.permanent and not error.blocked:
            result.update(reason="watch_network")
        else:
            result.update(reason="watch_http_rejected")
    elif isinstance(error, (RequestException, TimeoutError, ConnectionError, URLError)):
        result.update(reason="watch_network")
    elif isinstance(error, RuntimeError) and str(error) in (
        "hub_lease_expired",
        "http_session_lease_changed",
    ):
        # Raised by the HTTP shot before its next GET: the transport no longer
        # holds the shot's lease. A new shot on a new session is safe.
        result.update(reason="watch_lease_expired")
    elif isinstance(error, sqlite3.OperationalError) and (
        (getattr(error, "sqlite_errorcode", 0) & 255)
        in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    ):
        result.update(reason="watch_storage")
    body = getattr(error, "body", None)
    if body is None and result["reason"] == "watch_schema":
        # Keep enough provenance to investigate an unexpected exception without
        # retaining its message, locals, credentials or arbitrary response text.
        body = json.dumps(
            {
                "format": "freelancehunt-failure-v1",
                "exception_type": type(error).__name__,
                "frames": [
                    {
                        "module": frame.f_globals.get("__name__"),
                        "function": frame.f_code.co_name,
                        "line": line,
                    }
                    for frame, line in traceback.walk_tb(error.__traceback__)
                ],
            },
            sort_keys=True,
        ).encode("utf-8")
    if body is not None:
        path = Path(folder) / "failures" / (sha256(body).hexdigest() + ".bin")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with path.open("xb") as handle:
                handle.write(body)
        except FileExistsError:
            if path.read_bytes() != body:
                raise ValueError("failure_body_collision")
        result["body_path"] = path.relative_to(folder).as_posix()
    return result
