"""Bounded failure policy and secret-free exception locations for paid collection."""

from collections import deque
import sqlite3
import traceback

POLICY = {
    "version": 1,
    "consecutive_errors": 5,
    "window": 20,
    "window_errors": 10,
    "automatic_paid_retries": 0,
    "unavailable_requires_explicit_notice": True,
}


def exception_details(exc):
    # Exception messages/locals can include proxy credentials. Preserve type,
    # safe machine code, errno and every frame, never arbitrary repr(exc).
    message = str(exc)
    code = (
        message
        if type(exc) is ValueError and message.replace("_", "").isalnum()
        else type(exc).__name__
    )
    return {
        "code": code,
        "exception_type": type(exc).__name__,
        "errno": getattr(exc, "errno", None),
        "frames": [
            {"file": f.filename, "line": f.lineno, "function": f.name}
            for f in traceback.extract_tb(exc.__traceback__)
        ],
    }


class Health:
    def __init__(self):
        self.windows = {}
        self.streaks = {}

    def observe(self, channel, failed):
        window = self.windows.setdefault(channel, deque(maxlen=POLICY["window"]))
        window.append(bool(failed))
        self.streaks[channel] = self.streaks.get(channel, 0) + 1 if failed else 0
        if self.streaks[channel] >= POLICY["consecutive_errors"]:
            return "circuit_breaker_" + channel + "_consecutive_errors"
        if len(window) == POLICY["window"] and sum(window) >= POLICY["window_errors"]:
            return "circuit_breaker_" + channel + "_error_ratio"
        return None

    def snapshot(self):
        return {
            key: {"consecutive_errors": self.streaks[key], "recent": list(value)}
            for key, value in self.windows.items()
        }


def hard_failure(exc, stage, raw=None):
    code = exception_details(exc)["code"]
    status = (raw or {}).get("transport", {}).get("http_status")
    if status in (401, 402, 407, 429):
        return code
    if stage in ("state", "write", "diagnostic"):
        return code
    if isinstance(exc, (OSError, sqlite3.Error)):
        return code
    if code in (
        "insufficient_free_disk_space",
        "acquisition_status_unknown_no_automatic_retry",
        "acquisition_request_mismatch",
        "acquisition_file_mismatch",
    ):
        return code
    # Loader catches credential failures and returns a negative envelope.
    if (raw or {}).get("failure_stage") in ("credentials", "archive"):
        return code
    return None
