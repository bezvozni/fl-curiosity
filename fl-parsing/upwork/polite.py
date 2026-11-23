"""Shared, durable pacing by Hub-confirmed exit IP, including failed routes."""

from email.utils import parsedate_to_datetime
import ipaddress
import math
import re
import threading
import time

from .. import telemetry
from ..artifacts import read_json, write_json
from ..parallel import AdmissionStopped
from ..transport import HTTPFailure, HubTransport
from . import parser

ROUTE_BLOCKED = "Upwork Cloudflare route blocked"
RETRYABLE_ROUTE_FAILURES = frozenset({ROUTE_BLOCKED})


def cloudflare_route_blocked(error):
    """Recognize the retained hard-block page, not arbitrary account/access 403s."""
    if error.status_code != 403 or not isinstance(error.body, bytes):
        return False
    text = error.body[:65536].decode("utf-8", "replace").lower()
    title = re.search(r"<title[^>]*>(.*?)</title>", text, re.S)
    return bool(
        title
        and title[1].strip() == "attention required! | cloudflare"
        and 'id="cf-error-details"' in text
        and "you have been blocked" in text
    )


class RateGate:
    def __init__(
        self, stop, *, path=None, per_ip=15, global_pause=1, cooldown=120, clock=time.time
    ):
        self.stop, self.path, self.clock = stop, path, clock
        self.per_ip, self.global_pause, self.cooldown = per_ip, global_pause, cooldown
        self.lock = threading.Lock()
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
        with self.lock:
            now = self.clock()
            entry = self.state["ips"].setdefault(key, {"due": 0, "failures": 0})
            if error is None:
                entry["failures"] = 0
            else:
                entry["failures"] = min(8, entry["failures"] + 1)
                penalty = min(1800, self.cooldown * 2 ** (entry["failures"] - 1))
                if isinstance(error, HTTPFailure) and str(error) == ROUTE_BLOCKED:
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

    def get(self, url, *, _solution_retry=False, headers=None):
        if _solution_retry:
            return super().get(url, _solution_retry=True, headers=headers)
        try:
            result = super().get(url, headers=headers)
        except HTTPFailure as error:
            if error.status_code == 403 and parser.private_listing(error.body, url):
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
