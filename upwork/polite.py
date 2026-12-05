"""Shared, durable pacing by Hub-confirmed exit IP, including failed routes."""

from email.utils import parsedate_to_datetime
import ipaddress
import math
import re
import threading
import time
from curl_cffi import requests

from .. import captcha_ledger, telemetry
from ..artifacts import read_json, write_json
from ..parallel import AdmissionStopped
from ..transport import HTTPFailure, HubTransport
from . import parser

ROUTE_BLOCKED = "Upwork Cloudflare route blocked"
TARGET_NETWORK_FAILURE = "Upwork target network failure"
RETRYABLE_ROUTE_FAILURES = frozenset({ROUTE_BLOCKED, TARGET_NETWORK_FAILURE})
RETRYABLE_ADMISSION_FAILURES = frozenset(
    {
        "Solver failed: SolverAdmissionBlocked",
        "Solver failed: SolverSubmissionWindowTooShort",
    }
)


def cloudflare_route_blocked(error):
    """Recognize the retained hard-block page, not arbitrary account/access 403s."""
    if str(error) != "HTTP 403" or error.status_code != 403 or not isinstance(error.body, bytes):
        return False
    text = error.body[:65536].decode("utf-8", "replace").lower()
    title = re.search(r"<title[^>]*>(.*?)</title>", text, re.S)
    return bool(
        title
        and title[1].strip() == "attention required! | cloudflare"
        and 'id="cf-error-details"' in text
        and "you have been blocked" in text
    )


# Hub page-check outcomes for an Upwork page on one exit, best first.
ROUTE_CLEAR, ROUTE_PASSED, ROUTE_UNCHECKED, ROUTE_ERROR = range(4)
ROUTE_UNPAYABLE = frozenset({"failed", "blocked"})


def upwork_route_rank(provider):
    """Rank one Hub provider by its Upwork page check; None excludes it."""
    if not isinstance(provider, dict):
        return ROUTE_UNCHECKED
    checks = provider.get("page_checks")
    report = checks.get("upwork") if isinstance(checks, dict) else None
    if (
        not isinstance(report, dict)
        or not isinstance(provider.get("exit_ip"), str)
        or report.get("exit_ip") != provider["exit_ip"]
        or report.get("ip_changed", False) is not False
    ):
        # The check describes another exit, or none: it says nothing here.
        return ROUTE_UNCHECKED
    passability = report.get("passability")
    outcome = passability.get("last_outcome") if isinstance(passability, dict) else None
    if outcome in ROUTE_UNPAYABLE or report.get("result") == "blocked":
        return None
    if outcome == "clear" or report.get("captcha") is False and report.get("result") == "page":
        return ROUTE_CLEAR
    if outcome == "passed":
        return ROUTE_PASSED
    if outcome == "error" or report.get("result") == "error":
        return ROUTE_ERROR
    return ROUTE_UNCHECKED


class RateGate:
    def __init__(
        self, stop, *, path=None, per_ip=15, global_pause=1, cooldown=120, clock=time.time
    ):
        self.stop, self.path, self.clock = stop, path, clock
        self.per_ip, self.global_pause, self.cooldown = per_ip, global_pause, cooldown
        self.lock = threading.Lock()
        self.route_ips = set()
        self.state = (
            read_json(path) if path is not None and path.exists() else {"ips": {}, "global_due": 0}
        )

    def key(self, route):
        try:
            return str(ipaddress.ip_address(route["session_report"]["exit_ip"]))
        except (KeyError, TypeError, ValueError):
            # Unknown IP never creates independent capacity per worker/provider.
            return "unverified"

    def persist(self):
        if self.path is not None:
            write_json(self.path, self.state)

    def pin_provider(self, providers):
        """Prefer a currently eligible IP before asking Hub to acquire its lease.

        Hub's latest Upwork page check for the same exit orders the candidates:
        exits that showed no challenge first, then exits where a paid solve passed,
        then unchecked ones. Exits where the check's solve failed or Cloudflare
        blocked are not pinned, so they are not paid for again; when nothing else
        is eligible the caller falls back to Hub's own selection.
        """
        ranked = []
        for order, provider in enumerate(providers):
            rank = upwork_route_rank(provider)
            if rank is not None:
                ranked.append((rank, order, provider))
        ranked.sort(key=lambda item: item[:2])
        with self.lock:
            now = self.clock()
            for _, _, provider in ranked:
                if (
                    not isinstance(provider, dict)
                    or provider.get("healthy") is not True
                    or provider.get("available") is not True
                    or provider.get("auto_select") is False
                    or not isinstance(provider.get("id"), str)
                    or not provider["id"]
                    or not isinstance(provider.get("exit_ip"), str)
                ):
                    continue
                try:
                    address = str(ipaddress.ip_address(provider["exit_ip"]))
                except ValueError:
                    continue
                due = self.state["ips"].get(address, {}).get("due", 0)
                if address in self.route_ips or due - now > max(self.per_ip, self.global_pause):
                    continue
                self.route_ips.add(address)
                return provider["id"], address
        return None

    def hold(self, key, seconds):
        """Keep an IP out of admission without counting a site failure."""
        with self.lock:
            entry = self.state["ips"].setdefault(key, {"due": 0, "failures": 0})
            entry["due"] = max(entry["due"], self.clock() + seconds)
            self.persist()

    def reserve(self, key):
        """Return delay, or reserve one request now. Caller rechecks after every wait."""
        with self.lock:
            now = self.clock()
            entry = self.state["ips"].setdefault(key, {"due": 0, "failures": 0})
            delay = max(0, entry["due"] - now, self.state["global_due"] - now)
            if delay == 0:
                entry["due"] = now + self.per_ip
                self.state["global_due"] = now + self.global_pause
                self.persist()
            return delay

    def wait(self, key, max_wait=300):
        # Keep ordinary spacing, but return long IP penalties to the scheduler.
        # The pool closes this attempt's lease before a later retry acquires another.
        max_wait = min(max_wait, max(self.per_ip, self.global_pause))
        deadline = self.clock() + max_wait
        while not self.stop.is_set():
            delay = self.reserve(key)
            if delay == 0:
                return
            if self.clock() + delay > deadline:
                raise HTTPFailure("Upwork route cooling down")
            with telemetry.waiting("пауза для IP Upwork", delay):
                self.stop.wait(min(delay, 1))
        raise AdmissionStopped()

    def outcome(self, key, error=None, headers=None):
        # Local admission was refused; no new site response justifies another
        # penalty. Otherwise repeated waits can keep an IP cooling forever.
        if isinstance(error, HTTPFailure) and str(error) == "Upwork route cooling down":
            return
        with self.lock:
            now = self.clock()
            entry = self.state["ips"].setdefault(key, {"due": 0, "failures": 0})
            if error is None:
                entry["failures"] = 0
            else:
                entry["failures"] = min(8, entry["failures"] + 1)
                penalty = min(1800, self.cooldown * 2 ** (entry["failures"] - 1))
                if isinstance(error, HTTPFailure) and str(error) in (
                    ROUTE_BLOCKED,
                    # The solver could not pass this exit; do not pay again on it soon.
                    "Solver failed: SolverError: ERROR_CAPTCHA_UNSOLVABLE",
                ):
                    penalty = max(penalty, 1800)
                if (
                    isinstance(error, HTTPFailure)
                    and str(error) == "Not enough lease lifetime for solver"
                ):
                    penalty = self.per_ip
                retry = (headers or {}).get("Retry-After") or (headers or {}).get("retry-after")
                try:
                    requested = float(retry)
                except (ValueError, TypeError):
                    try:
                        requested = parsedate_to_datetime(retry).timestamp() - now
                    except (ValueError, TypeError, OverflowError):
                        requested = 0
                if not math.isfinite(requested):
                    requested = 0
                entry["due"] = max(entry["due"], now + penalty, now + requested)
            self.persist()


class PoliteTransport(HubTransport):
    def __init__(self, *args, gate, **kwargs):
        super().__init__(*args, **kwargs)
        self.rate_gate = gate
        self._admission_ip = None

    def _open(self):
        if self.gateway is not None:
            return super()._open()
        selected = None
        status = getattr(self.hub, "status", None)
        if self.route is None and self.provider == "auto" and callable(status):
            try:
                snapshot = status()
            except (OSError, ValueError):
                snapshot = None
            if isinstance(snapshot, dict) and isinstance(snapshot.get("providers"), list):
                selected = self.rate_gate.pin_provider(snapshot["providers"])
        if selected is None:
            return super()._open()
        requested = self.provider
        self.provider = selected[0]
        try:
            # Hub still validates health, domain ownership and the final exit.
            # The normal gate rechecks that actual IP before every target GET.
            return super()._open()
        finally:
            self.provider = requested
            self._admission_ip = selected[1]
            if self.route is None:
                self._unpin_provider()

    def _unpin_provider(self):
        with self.rate_gate.lock:
            self.rate_gate.route_ips.discard(self._admission_ip)
            self._admission_ip = None

    def _release_unconfirmed(self, route):
        # Hub may still hold this lease until its TTL; keep the IP out of
        # admission until then without counting a site failure.
        try:
            remaining = float(route.get("expires_at", 0)) - time.time()
        except (TypeError, ValueError):
            remaining = 900
        self.rate_gate.hold(self.rate_gate.key(route), max(0, min(900, remaining)))

    def close(self):
        try:
            return super().close()
        finally:
            if self.route is None:
                self._unpin_provider()

    def get(self, url, *, headers=None):
        before = self.solves
        try:
            return self._polite_get(url, headers=headers)
        finally:
            path = getattr(self.rate_gate, "path", None)
            if self.solves > before and path is not None:
                captcha_ledger.record(path.parent, self.solves - before)

    def _polite_get(self, url, *, headers=None):
        try:
            result = super().get(url, headers=headers)
        except requests.exceptions.RequestException:
            # Solver submissions are already wrapped by HubTransport._solve.
            # A raw curl exception here belongs to the read-only target GET,
            # including a GET after a normalized ready result, not a paid POST.
            error = HTTPFailure(TARGET_NETWORK_FAILURE)
            self.rate_gate.outcome(self.rate_gate.key(self.route), error)
            raise error from None
        except HTTPFailure as error:
            if str(error) in RETRYABLE_ADMISSION_FAILURES:
                # No submission occurred. Keep the existing IP admission time
                # and failure history; provider readiness says nothing about it.
                raise
            if (
                getattr(error, "_resource_target_failure", False)
                and str(error) == "Solver route network failure"
            ):
                # ResourceSession has settled the solve; this failure came from
                # the bounded target reader, so retain Upwork's restart/backoff reason.
                target_error = HTTPFailure(TARGET_NETWORK_FAILURE)
                self.rate_gate.outcome(self.rate_gate.key(self.route), target_error)
                raise target_error from None
            if (
                str(error) == "HTTP 403"
                and error.status_code == 403
                and parser.private_listing(error.body, url)
            ):
                self.rate_gate.outcome(self.rate_gate.key(self.route))
                raise HTTPFailure(
                    parser.JOB_PRIVATE,
                    body=error.body,
                    status_code=403,
                    blocked=True,
                    permanent=True,
                ) from None
            if cloudflare_route_blocked(error):
                blocked = HTTPFailure(
                    ROUTE_BLOCKED,
                    body=error.body,
                    status_code=error.status_code,
                    blocked=True,
                    permanent=True,
                )
                self.rate_gate.outcome(self.rate_gate.key(self.route), blocked, self.last_headers)
                raise blocked from None
            self.rate_gate.outcome(self.rate_gate.key(self.route), error, self.last_headers)
            raise
        self.rate_gate.outcome(self.rate_gate.key(self.route))
        return result

    def _before_http_request(self):
        self.rate_gate.wait(
            self.rate_gate.key(self.route),
            max_wait=min(300, max(0, self.deadline - time.monotonic() - 70)),
        )
