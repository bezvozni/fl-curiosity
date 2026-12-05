"""Classify a failed request: retry later, cool the route down, or quarantine the task."""

import json
import re
import sqlite3
import traceback
from hashlib import sha256
from pathlib import Path
from urllib.error import URLError

from curl_cffi.requests.exceptions import RequestException

from ...artifacts import read_json, write_json
from ...model import BlockedError
from ...transport import RETRYABLE_CHALLENGES, HTTPFailure, HubMaintenance


class StopRequested(Exception):
    pass


class RouteCoolingDown(HubMaintenance):
    pass


class ReleaseUnknown(HTTPFailure):
    def __init__(self):
        super().__init__("watch_release_unknown", blocked=True, permanent=True)


# Historical route-exclusion constant kept for diagnostic reference.
SOLVE_EXCLUDED_ROUTES = ("hide-me-switzerland", "proton", "warp")


def _solver_slot_timeout(error):
    """Only the exact public pre-submission slot timeout of the shared pool."""
    cause = error.__cause__ or error.__context__
    return (
        type(cause).__name__ == "SolverError"
        and str(cause) == "solver_queue_timeout"
        and getattr(cause, "submission_attempted", False) is not True
    )


def failure_info(error, folder, attempts=1):
    """Persist a fixed classification, never a network exception's secret text."""
    status = getattr(error, "status_code", None) or None
    result = {
        "reason": "watch_schema",
        "http_status": status,
        "blocked": False,
        "retry_after": None,
        "solver_reason": {
            "Solver route network failure": "route_network",
            "Not enough lease lifetime for solver": "lease_too_short",
            "Solver failed: SolverError: ERROR_PROXY_CONNECTION_FAILED": "provider_proxy_failed",
            "Solver failed: SolverError: ERROR_CAPTCHA_UNSOLVABLE": "provider_unsolvable",
            "Solver failed: SolverError: ERROR_NO_SLOT_AVAILABLE": "provider_busy",
            "Solver failed: SolverAdmissionBlocked": "previous_task_unsettled",
            "Solver failed: SolverAttemptUnresolved": "attempt_unresolved",
            "Solver failed: SolverSubmissionWindowTooShort": "lease_too_short",
        }.get(str(error)),
    }
    error_type = type(error).__name__
    if isinstance(error, StopRequested):
        result["reason"] = "watch_stopped"
    elif error_type == "SolverSubmissionWindowTooShort":
        result.update(reason="watch_lease_expired", retry_after=30, solver_reason="lease_too_short")
    elif error_type == "SolverAdmissionBlocked":
        result.update(
            reason="watch_solver_wait",
            blocked=True,
            retry_after=60,
            solver_reason="previous_task_unsettled",
        )
    elif error_type == "SolverCredentialsUnavailable":
        result.update(reason="watch_solver_wait", retry_after=60)
    elif error_type == "SolverAttemptUnresolved":
        result.update(
            reason="watch_solver_attempt_unresolved",
            retry_after=300,
            solver_reason="attempt_unresolved",
        )
    elif error_type == "SolverUnsettled":
        result.update(reason="watch_payment_unknown", blocked=True)
    elif isinstance(error, HubMaintenance):
        result.update(reason="watch_maintenance", retry_after=30)
        # Only fixed codes are kept; other text could carry private details.
        detail = "route_cooldown" if isinstance(error, RouteCoolingDown) else error.detail
        # "SolverError: ERROR_X" names its cause before the first colon.
        code = detail.split(":")[0].strip() if isinstance(detail, str) else ""
        known = re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,79}", code)
        if known and "//" not in detail:
            result["maintenance_cause"] = code
        else:
            result["maintenance_cause"] = "unknown_" + type(error).__name__
    elif isinstance(error, BlockedError):
        result.update(reason="watch_access", blocked=True, retry_after=1800)
    elif isinstance(error, HTTPFailure):
        if isinstance(error, ReleaseUnknown):
            result.update(reason="watch_release_unknown", blocked=True)
        elif str(error) == "Hub lease acquisition outcome unknown":
            result.update(reason="watch_acquire_unknown", blocked=True)
        elif str(error) == "Solver failed: SolverAdmissionBlocked":
            result.update(reason="watch_solver_wait", blocked=True, retry_after=60)
        elif str(error) == "Solver failed: SolverAttemptUnresolved":
            result.update(reason="watch_solver_attempt_unresolved", retry_after=300)
        elif str(error) in (
            "Solver route network failure",
            "Solver failed: SolverError: ERROR_PROXY_CONNECTION_FAILED",
        ):
            result.update(reason="watch_network", retry_after=60)
        elif str(error) in (
            "Not enough lease lifetime for solver",
            "Solver failed: SolverSubmissionWindowTooShort",
        ):
            result.update(reason="watch_lease_expired", retry_after=30)
        elif str(error) in RETRYABLE_CHALLENGES:
            result.update(
                reason=(
                    "watch_access"
                    if str(error) == "Browser challenge"
                    else "watch_solver_known_failure"
                ),
                blocked=True,
                retry_after=1800 if str(error) == "Browser challenge" else 300,
            )
        elif str(error) == "Solver failed: SolverError" and _solver_slot_timeout(error):
            # The shared local slot pool timed out before any solver state write
            # or POST: nothing was submitted or paid. Wait for a free slot with
            # a fresh lease instead of quarantining the URL forever.
            result.update(
                reason="watch_solver_wait", retry_after=60, solver_reason="solver_queue_timeout"
            )
        elif str(error).startswith("Solver failed:"):
            result.update(
                reason=(
                    "watch_payment_unknown"
                    if str(error).startswith("Solver failed: SolverUnsettled")
                    else "watch_solver_unresolved"
                ),
                blocked=True,
            )
        elif str(error) in ("HTTP 401", "HTTP 403"):
            result.update(reason="watch_access", blocked=True, retry_after=1800)
        elif status == 429:
            result.update(reason="watch_rate_limit", retry_after=1800)
        elif status is not None and status >= 500:
            result.update(reason="watch_network", retry_after=min(1800, 30 * 2 ** min(attempts, 5)))
        elif status is None and not error.permanent and not error.blocked:
            result.update(reason="watch_network", retry_after=60)
        else:
            result.update(reason="watch_http_rejected", blocked=error.blocked)
    elif isinstance(error, (RequestException, TimeoutError, ConnectionError, URLError)):
        result.update(reason="watch_network", retry_after=min(1800, 30 * 2 ** min(attempts, 5)))
    elif isinstance(error, RuntimeError) and str(error) in (
        "hub_lease_expired",
        "http_session_lease_changed",
    ):
        # Raised by the HTTP shot before its next GET: the transport no longer
        # holds the shot's lease. A new shot on a new session is safe.
        result.update(reason="watch_lease_expired", retry_after=30)
    elif isinstance(error, sqlite3.OperationalError) and (
        (getattr(error, "sqlite_errorcode", 0) & 255)
        in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    ):
        result.update(reason="watch_storage", retry_after=30)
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
        if isinstance(error, HTTPFailure) and str(error).startswith("Solver failed:"):
            # The shared wrapper deliberately sanitizes its message. Keep only
            # a public typed cause/code beside the original response, so a
            # local resource failure is distinguishable from vendor rejection.
            # This private provenance never changes retry or payment policy.
            cause = error.__cause__ or error.__context__
            cause_name = type(cause).__name__ if cause is not None else ""
            public = cause_name in (
                "ResourceSessionError",
                "SolverError",
                "SolverAdmissionBlocked",
                "SolverAttemptUnresolved",
                "SolverCredentialsUnavailable",
                "SolverSubmissionWindowTooShort",
                "SolverUnsettled",
            )
            code = getattr(cause, "code", None) if public else None
            if not (
                isinstance(code, str)
                and re.fullmatch(r"(?:resource|checkpoint|session|solver)_[a-z_]{1,80}", code)
            ):
                code = None
            if (
                code is None
                and cause_name == "SolverError"
                and str(cause)
                in {
                    "solver_queue_timeout",
                    "solver_deadline_exceeded",
                    "solver_solution_invalid",
                    "solver_target_or_proxy_invalid",
                    "solver_control_http_failure",
                    "solver_control_result_unknown",
                    "solver_local_state_or_result_unknown",
                    "captchaai_response_unrecognized",
                }
            ):
                code = str(cause)
            attempted = getattr(cause, "submission_attempted", None) if public else None
            provider = re.fullmatch(r"Solver failed: SolverError: (ERROR_[A-Z_]{1,80})", str(error))
            known_type = public or type(cause) in (
                TypeError,
                ValueError,
                AttributeError,
                KeyError,
                RuntimeError,
            )
            metadata = {
                "format": "freelancehunt-solver-failure-v1",
                "body_path": result["body_path"],
                "cause_type": type(cause).__name__ if known_type else None,
                "cause_code": code,
                "provider_error": provider.group(1) if provider is not None else None,
                "submission_attempted": attempted if type(attempted) is bool else None,
                "frames": [
                    {
                        "module": frame.f_globals.get("__name__"),
                        "function": frame.f_code.co_name,
                        "line": line,
                    }
                    for frame, line in traceback.walk_tb(
                        cause.__traceback__ if known_type else None
                    )
                ],
            }
            digest = sha256(json.dumps(metadata, sort_keys=True).encode("utf-8")).hexdigest()
            metadata_path = path.with_name(digest + ".solver.json")
            if metadata_path.exists():
                if read_json(metadata_path) != metadata:
                    raise ValueError("solver_failure_provenance_collision")
            else:
                write_json(metadata_path, metadata)
    return result
