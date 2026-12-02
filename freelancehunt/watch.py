"""Continuous discovery and bounded native entity shots, with durable recovery."""

import argparse
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
import traceback
from urllib.error import URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from curl_cffi.requests.exceptions import RequestException
from session_provider import (
    create_solver,
    ResourceSessionError,
    SolverAdmissionBlocked,
    SolverAttemptUnresolved,
    SolverCredentialsUnavailable,
    SolverError,
    SolverSubmissionWindowTooShort,
    SolverUnsettled,
    VPNHubClient,
)

from .. import telemetry
from ..artifacts import read_json, run_lock, write_json
from ..model import BlockedError
from ..transport import HubMaintenance, HTTPFailure, HubTransport, RETRYABLE_CHALLENGES
from . import parser
from .http import DOMAINS
from .shots import shot_pool
from .watch_store import WatchStore, entity

ROOT = Path(__file__).resolve().parent / "state"
HTML_LEASE_SECONDS = 3600


class StopRequested(Exception):
    pass


class RouteCoolingDown(HubMaintenance):
    pass


class ReleaseUnknown(HTTPFailure):
    def __init__(self):
        super().__init__("watch_release_unknown", blocked=True, permanent=True)


# Route families whose exits CaptchaAI almost never solved for FH Cloudflare
# (27–29.11: proton 7/279, warp 4/61, hide-me-switzerland 1/47 ready). They held
# shared solver slots for minutes. API polls without a solver are unaffected.
SOLVE_EXCLUDED_ROUTES = ("hide-me-switzerland", "proton", "warp")


class SolveHubClient(VPNHubClient):
    """FH HTML leases: skip routes that cannot pass the FH challenge."""

    def acquire(self, *args, **options):
        if options.get("external"):
            options.setdefault("exclude", SOLVE_EXCLUDED_ROUTES)
        return super().acquire(*args, **options)


class SourceHubClient(VPNHubClient):
    """Bound API recovery without changing the SDK's same-request-ID protocol."""

    def acquire(self, *args, **options):
        # The default SDK recovery can occupy this sole source owner for ten
        # minutes. An uncertain API request may instead remain quarantined while
        # a later independent read-only poll proceeds. A control call already
        # in progress still owns its normal SDK timeout and must finish first.
        options.setdefault("recovery_wait_seconds", 60)
        return super().acquire(*args, **options)


def public_url(url):
    parts = urlsplit(url)
    if (
        parts.scheme == "https"
        and parts.netloc == "api.freelancehunt.com"
        and parts.path == "/v2/projects"
    ):
        query = [
            (key, value)
            for key, value in parse_qsl(parts.query)
            if key in ("page[size]", "page[number]") and value.isdigit()
        ]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))
    try:
        return entity(url)[2]
    except ValueError:
        return None


def capture_complete(kind, data):
    if kind == "project":
        return all(
            (data.get(key) or {}).get("complete") is True for key in ("load", "bids", "attachment")
        )
    if kind == "showcase":
        return data.get("complete") is True
    complete = (data.get("load") or {}).get("complete") is True and (data.get("reviews") or {}).get(
        "complete"
    ) is True
    if kind == "freelancer":
        portfolio = data.get("portfolio") or {}
        complete = (
            complete
            and portfolio.get("complete") is True
            and portfolio.get("links_complete") is True
        )
    return complete


class RequestGate:
    def __init__(self, folder, stop, pause, per_ip_pause):
        self.path = Path(folder) / "route-cooldowns.json"
        self.stop, self.pause, self.per_ip_pause = stop, pause, per_ip_pause
        self.lock = threading.Lock()
        self.last = 0
        self.ip_last = {}
        self.cooldowns = read_json(self.path) if self.path.exists() else {}

    def admit(self, fingerprint, *, scope="html"):
        cooldown_key = "api:" + fingerprint if scope == "api" else fingerprint
        while not self.stop.is_set():
            with self.lock:
                if self.cooldowns.get(cooldown_key, 0) > time.time():
                    raise RouteCoolingDown()
                now = time.monotonic()
                delay = (
                    max(
                        self.last + self.pause, self.ip_last.get(fingerprint, 0) + self.per_ip_pause
                    )
                    - now
                )
                if delay <= 0:
                    self.last = self.ip_last[fingerprint] = now
                    return
            self.stop.wait(min(0.2, delay))
        raise StopRequested()

    def reject(self, fingerprint, seconds, *, scope="html"):
        with self.lock:
            self.cooldowns = {
                key: until for key, until in self.cooldowns.items() if until > time.time()
            }
            key = "api:" + fingerprint if scope == "api" else fingerprint
            self.cooldowns[key] = time.time() + seconds
            write_json(self.path, self.cooldowns)


class PoliteTransport(HubTransport):
    def __init__(self, domains, gate, **options):
        super().__init__(domains, **options)
        self.gate = gate
        self.maintenance_wait_seconds = 0
        self.request_scope = "html"
        self.challenge_acceptance = None

    def _before_http_request(self):
        ip = self.route.get("session_report", {}).get("exit_ip")
        if not isinstance(ip, str) or not ip:
            raise HTTPFailure("watch_route_identity_unknown", permanent=True)
        fingerprint = sha256(ip.encode("utf-8")).hexdigest()
        if self.request_scope == "api":
            self.gate.admit(fingerprint, scope="api")
        else:
            self.gate.admit(fingerprint)

    def close(self):
        try:
            super().close()
        except Exception:
            raise ReleaseUnknown() from None

    def _solve(self, url):
        if urlsplit(url).hostname not in self.solver.domains:
            raise HTTPFailure("watch_solver_target_not_allowed", permanent=True)
        # The HTTP shot may also fetch media. The managed CAPTCHA context is
        # strictly the explicitly supported FH target on that same borrowed lease.
        original = self.domains
        lease_before = (self.route or {}).get("lease_id")
        challenge = self._challenge_response
        try:
            self.domains = tuple(self.solver.domains)
            result = super()._solve(url)
            body, status, effective = result
            if (
                isinstance(lease_before, str)
                and lease_before
                and lease_before == (self.route or {}).get("lease_id")
                and challenge is not None
                and 200 <= status < 300
                and not self._challenge(body, self.last_headers, url=effective, status=status)
            ):
                self.challenge_acceptance = {
                    "challenge_http_status": challenge[1],
                    "challenge_sha256": sha256(challenge[0]).hexdigest(),
                    "accepted_http_status": status,
                    "accepted_sha256": sha256(body).hexdigest(),
                    "lease_fingerprint": sha256(lease_before.encode("utf-8")).hexdigest(),
                    "same_lease": True,
                }
            return result
        finally:
            self.domains = original

    def get(self, url, **options):
        self.challenge_acceptance = None
        self.request_scope = "api" if urlsplit(url).hostname == "api.freelancehunt.com" else "html"
        try:
            return super().get(url, **options)
        except HTTPFailure as error:
            # The wrapper retains the original challenge's HTTP 403 for these
            # solver failures. It does not establish a target IP ban. Retain
            # the normal rejection for an actual site HTTP 401 or 429.
            solver_failure_challenge = error.status_code == 403 and str(error) in (
                "Solver route network failure",
                "Solver failed: SolverError: ERROR_PROXY_CONNECTION_FAILED",
                "Solver failed: SolverError: ERROR_CAPTCHA_UNSOLVABLE",
            )
            if (
                not solver_failure_challenge
                and not (str(error) == "Solver failed: SolverError" and _solver_slot_timeout(error))
                and str(error)
                not in (
                    "Solver failed: SolverAdmissionBlocked",
                    "Solver failed: SolverAttemptUnresolved",
                    "Solver failed: SolverSubmissionWindowTooShort",
                )
                and (error.status_code in (401, 403, 429) or str(error) == "Browser challenge")
            ):
                ip = (self.route or {}).get("session_report", {}).get("exit_ip")
                if isinstance(ip, str) and ip:
                    self.gate.reject(
                        sha256(ip.encode("utf-8")).hexdigest(), 1800, scope=self.request_scope
                    )
            raise


def _solver_slot_timeout(error):
    """Only the exact public pre-submission slot timeout of the shared pool."""
    cause = error.__cause__ or error.__context__
    return (
        type(cause) is SolverError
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
    if isinstance(error, StopRequested):
        result["reason"] = "watch_stopped"
    elif isinstance(error, SolverSubmissionWindowTooShort):
        result.update(reason="watch_lease_expired", retry_after=30, solver_reason="lease_too_short")
    elif isinstance(error, SolverAdmissionBlocked):
        result.update(
            reason="watch_solver_wait",
            blocked=True,
            retry_after=60,
            solver_reason="previous_task_unsettled",
        )
    elif isinstance(error, SolverCredentialsUnavailable):
        # The public bootstrap type guarantees no acquire, GET or paid POST in
        # this call. Older untyped failures and their guards remain untouched.
        result.update(reason="watch_solver_wait", retry_after=60)
    elif isinstance(error, SolverAttemptUnresolved):
        result.update(
            reason="watch_solver_attempt_unresolved",
            retry_after=300,
            solver_reason="attempt_unresolved",
        )
    elif isinstance(error, SolverUnsettled):
        result.update(reason="watch_payment_unknown", blocked=True)
    elif isinstance(error, HubMaintenance):
        result.update(reason="watch_maintenance", retry_after=30)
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
            public = isinstance(cause, (ResourceSessionError, SolverError))
            code = getattr(cause, "code", None) if public else None
            if not (
                isinstance(code, str)
                and re.fullmatch(r"(?:resource|checkpoint|session|solver)_[a-z_]{1,80}", code)
            ):
                code = None
            if (
                code is None
                and isinstance(cause, SolverError)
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


def run(
    *,
    folder=ROOT / "watch",
    database=ROOT / "freelancehunt.sqlite",
    workers=8,
    interval=60,
    pause=1,
    per_ip_pause=5,
    project_refresh=900,
    profile_refresh=86400,
    provider="auto",
    solve_challenges=False,
    stop_requested=None,
):
    if type(workers) is not int or not 1 <= workers <= 256:
        raise ValueError("invalid_worker_count")
    for value, minimum in (
        (interval, 30),
        (pause, 0),
        (per_ip_pause, 0),
        (project_refresh, 60),
        (profile_refresh, 60),
    ):
        if not math.isfinite(value) or value < minimum:
            raise ValueError("invalid_watch_interval")
    folder = Path(folder).resolve()
    stop = threading.Event()
    started = time.time()
    state = {
        "pid": os.getpid(),
        "started_at": started,
        "running": True,
        "workers": workers,
        "solve_challenges": solve_challenges,
        "fatal": False,
        "last_error": None,
        "last_save": None,
    }
    commit = os.environ.get("FH_SOURCE_COMMIT", "")
    state["source_commit"] = (
        commit if len(commit) == 40 and all(c in "0123456789abcdef" for c in commit) else None
    )
    future = source_task = None
    source_context = source_transport = None
    saved_at = refreshed_at = 0
    active = {}

    with run_lock(folder):
        queue = WatchStore(
            folder, database, project_refresh=project_refresh, profile_refresh=profile_refresh
        )
        queue.recover()
        gate = RequestGate(folder, stop, pause, per_ip_pause)

        def keep_claims():
            for task in tuple(active.values()):
                queue.keep_claim(task)

        def stopping():
            if (folder / "STOP").exists() or (stop_requested is not None and stop_requested()):
                stop.set()
            return stop.is_set()

        def transport_factory(number, selected):
            solver = (
                create_solver(
                    "https://freelancehunt.com/",
                    challenge_type="cloudflare",
                    allowed_domains=("freelancehunt.com",),
                )
                if solve_challenges
                else None
            )
            # A solved Cloudflare challenge stays valid on the same IP; a long
            # lease lets many pages use it instead of one solve per 15 minutes.
            # Hub may end an external lease earlier (tunnel expiry): that is the
            # ordinary hub_lease_expired retry with a new session, no IP penalty.
            return PoliteTransport(
                DOMAINS,
                gate,
                provider=selected or provider,
                solver=solver,
                ttl_seconds=HTML_LEASE_SECONDS,
                hub=SolveHubClient(),
            )

        def close_source():
            nonlocal source_context, source_transport
            context = source_context
            source_context = source_transport = None
            if context is not None:
                context.__exit__(None, None, None)

        def fetch_source(task):
            nonlocal source_context, source_transport
            if source_context is None:
                source_context = PoliteTransport(
                    parser.DOMAINS, gate, provider=provider, hub=SourceHubClient()
                )
                source_transport = source_context.__enter__()
            try:
                return source_transport.get(task["url"])
            except BaseException:
                close_source()
                raise

        def record_error(task, error):
            failure = failure_info(error, folder, task["attempts"])
            if (
                task["kind"] == "listing"
                and failure["reason"] == "watch_network"
                and failure["http_status"] is None
            ):
                failure["retry_after"] = min(60, failure["retry_after"])
            if failure["reason"] == "watch_stopped":
                with queue.store.db:
                    queue.store.db.execute(
                        "UPDATE tasks SET status='pending',owner=NULL,lease_until=NULL WHERE id=?",
                        (task["id"],),
                    )
            else:
                queue.fail(task, failure)
                state["last_error"] = {
                    "at": time.time(),
                    "task_id": task["id"],
                    "attempt": task["attempts"],
                    "kind": "source" if task["kind"] == "listing" else entity(task["url"])[0],
                    "url": public_url(task["url"]),
                    **{k: v for k, v in failure.items() if k != "body_path"},
                }

        def complete_source(completed, task):
            body, status = None, 0
            try:
                while not completed.done():
                    keep_claims()
                    time.sleep(0.1)
                queue.keep_claim(task)
                body, status, effective = completed.result()
                queue.finish_discovery(task, body, status, effective)
            except Exception as error:
                if body is not None:
                    error = HTTPFailure(
                        "watch_source_schema", body=body, status_code=status, permanent=True
                    )
                record_error(task, error)
            finally:
                active.pop(task["id"], None)

        def snapshot(force=False):
            nonlocal saved_at
            if force or time.monotonic() - saved_at >= 2:
                state.update(queue.snapshot(), updated_at=time.time(), uptime=time.time() - started)
                try:
                    write_json(folder / "process.json", state)
                except OSError as error:
                    # A Windows reader may keep this auxiliary status file open.
                    # Retry at the next snapshot instead of discarding accepted
                    # HTTP results while the pool drains after a status failure.
                    # Capture, queue and native-store errors still propagate.
                    if getattr(error, "winerror", None) not in (5, 32, 33):
                        raise
                observation = telemetry.CURRENT.get()
                if observation is not None:
                    observation.snapshot(fh_watch=deepcopy(state))
                saved_at = time.monotonic()

        def tick():
            nonlocal future, source_task, refreshed_at
            stopping()
            keep_claims()
            if future is not None and future.done():
                completed, task = future, source_task
                future = source_task = None
                complete_source(completed, task)
            queue.retry_due()
            if not stop.is_set() and time.monotonic() - refreshed_at >= 60:
                queue.refresh_due()
                refreshed_at = time.monotonic()
            if not stop.is_set() and future is None:
                source_task = queue.discovery_task(interval)
                if source_task:
                    active[source_task["id"]] = source_task
                    future = source_pool.submit(copy_context().run, fetch_source, source_task)
            snapshot()

        def jobs():
            while not stopping():
                tick()
                job = queue.next_job()
                if job is not None and queue.capture_path(job["task"]).exists():
                    try:
                        queue.finish_entity(job)
                    except Exception as error:
                        record_error(job["task"], error)
                    continue
                if job is not None:
                    active[job["task"]["id"]] = job["task"]
                yield job

        try:
            with telemetry.observe("freelancehunt", "fl_parsing.freelancehunt.watch"):
                with ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="fh-source"
                ) as source_pool:
                    try:
                        with shot_pool(
                            workers=workers,
                            transport_factory=transport_factory,
                            on_raw=queue.archive_raw,
                            recycle_on_error=True,
                            on_tick=tick,
                            on_failure=lambda number, job, error: failure_info(
                                error, folder, job["task"]["attempts"]
                            ),
                        ) as collect:
                            for event in collect(jobs()):
                                job, task = event["job"], event["job"]["task"]
                                queue.keep_claim(task)
                                if "data" in event:
                                    try:
                                        kind = queue.finish_entity(job, event["data"])
                                        state["last_save"] = {
                                            "at": time.time(),
                                            "task_id": task["id"],
                                            "attempt": task["attempts"],
                                            "kind": kind,
                                            "url": public_url(task["url"]),
                                            "complete": capture_complete(kind, event["data"]),
                                        }
                                    except Exception as error:
                                        record_error(task, error)
                                else:
                                    failure = event.get("failure", {"reason": "watch_schema"})
                                    if event.get("cleanup_error"):
                                        failure = {
                                            "reason": "watch_release_unknown",
                                            "blocked": True,
                                        }
                                    elif event.get("failure_observer_error"):
                                        failure = {
                                            "reason": "watch_failure_capture",
                                            "blocked": True,
                                        }
                                    if failure["reason"] == "watch_stopped":
                                        record_error(task, StopRequested())
                                    else:
                                        queue.fail(task, failure)
                                        state["last_error"] = {
                                            "at": time.time(),
                                            "task_id": task["id"],
                                            "attempt": task["attempts"],
                                            "kind": job["kind"],
                                            "url": public_url(task["url"]),
                                            **{
                                                k: v for k, v in failure.items() if k != "body_path"
                                            },
                                        }
                                active.pop(task["id"], None)
                                snapshot(force=True)
                    finally:
                        stop.set()
                        try:
                            if future is not None:
                                complete_source(future, source_task)
                        finally:
                            source_pool.submit(copy_context().run, close_source).result()
                state["running"] = False
                snapshot(force=True)
        except BaseException:
            state.update(running=False, fatal=True)
            snapshot(force=True)
            raise
        finally:
            stop.set()
            queue.close()
    return state


def main(argv=None):
    parser_cli = argparse.ArgumentParser(description=__doc__)
    parser_cli.add_argument("--workers", type=int, default=8)
    parser_cli.add_argument("--folder", type=Path, default=ROOT / "watch")
    parser_cli.add_argument("--db", type=Path, default=ROOT / "freelancehunt.sqlite")
    parser_cli.add_argument("--provider", default="auto")
    parser_cli.add_argument("--interval", type=float, default=60)
    parser_cli.add_argument("--pause", type=float, default=1)
    parser_cli.add_argument("--per-ip-pause", type=float, default=5)
    parser_cli.add_argument("--project-refresh", type=float, default=900)
    parser_cli.add_argument("--profile-refresh", type=float, default=86400)
    parser_cli.add_argument("--solve-challenges", action="store_true")
    args = parser_cli.parse_args(argv)
    result = run(
        folder=args.folder,
        database=args.db,
        workers=args.workers,
        interval=args.interval,
        pause=args.pause,
        per_ip_pause=args.per_ip_pause,
        project_refresh=args.project_refresh,
        profile_refresh=args.profile_refresh,
        provider=args.provider,
        solve_challenges=args.solve_challenges,
    )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
