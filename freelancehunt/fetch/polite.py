"""Request pacing shared by all workers: global and per-IP pauses, saved cooldowns, STOP."""

import threading
import time
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from ...artifacts import read_json, write_json
from ...transport import HTTPFailure, HubTransport
from ..failures import (
    ReleaseUnknown,
    RouteCoolingDown,
    StopRequested,
    _solver_slot_timeout,
)


class RequestGate:
    def __init__(self, folder, stop, pause, per_ip_pause):
        self.path = Path(folder) / "route-cooldowns.json"
        self.stop, self.pause, self.per_ip_pause = stop, pause, per_ip_pause
        self.lock = threading.Lock()
        self.last = 0
        self.ip_last = {}
        self.cooldowns = read_json(self.path) if self.path.exists() else {}
        self.solves_path = Path(folder) / "captcha-solves.json"
        self.solves = read_json(self.solves_path) if self.solves_path.exists() else {}

    def count_solves(self, number):
        """Solved CAPTCHAs per UTC day; the gateway does not report their cost."""
        with self.lock:
            day = time.strftime("%Y-%m-%d", time.gmtime())
            self.solves[day] = self.solves.get(day, 0) + number
            try:
                write_json(self.solves_path, self.solves)
            except OSError:
                pass  # The next solve writes the same totals; never lose a page for it.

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

    def get(self, url, **options):
        self.challenge_acceptance = None
        before = self.solves
        try:
            return self._polite_get(url, **options)
        finally:
            if self.solves > before:
                self.gate.count_solves(self.solves - before)

    def _polite_get(self, url, **options):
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
