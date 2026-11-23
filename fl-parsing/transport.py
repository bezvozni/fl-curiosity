"""HTTP session bound to one existing Hub lease; never direct fallback."""

import time
from urllib.error import HTTPError
import threading
from contextlib import closing
from urllib.parse import urljoin, urlsplit

from curl_cffi import requests

from antibot_bypass import VPNHubClient, VPNHubMaintenanceTimeout, session_domains
from . import telemetry
from .model import BlockedError, ParseError

REQUEST_DEADLINE_SECONDS = 70


class HubMaintenance(TimeoutError):
    """Pre-resource acquisition only: no lease, resource GET or solver submission."""

    retry_after_seconds = 5

    def __init__(self):
        super().__init__("hub_maintenance")


# Known completed outcomes, or preflight rejection before any paid submission.
# Unknown solver/payment outcomes must never enter this retry set.
RETRYABLE_CHALLENGES = frozenset(
    {
        "Browser challenge",
        # This preflight fails before a paid task is submitted.
        # The transport has closed before the normal monitor pause.
        "Not enough lease lifetime for solver",
        "Solver failed: SolverError: ERROR_CAPTCHA_UNSOLVABLE",
        "Solver failed: SolverError: ERROR_NO_SLOT_AVAILABLE",
        "Solver route network failure",
    }
)


def validate_url(url, domains):
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.hostname not in domains
        or parts.username
        or parts.password
        or parts.port not in (None, 443)
    ):
        raise ParseError("Request URL is outside the platform HTTPS allowlist")
    return url


class HTTPFailure(RuntimeError):
    def __init__(self, message, *, body=None, status_code=0, blocked=False, permanent=False):
        super().__init__(message)
        self.body = body
        self.status_code = status_code
        self.blocked = blocked
        self.permanent = permanent


class SolveBudget:
    """A submission limit shared by all transports of one invocation."""

    def __init__(self, limit):
        self.remaining = limit
        self.lock = threading.Lock()

    def claim(self):
        with self.lock:
            if self.remaining <= 0:
                return False
            self.remaining -= 1
            return True


class _SolveBudgetExhausted(Exception):
    pass


class _BudgetedSolver:
    """Keep parser accounting at the actual managed paid-submission boundary."""

    def __init__(self, transport):
        self.transport = transport
        self.started = False

    def __getattr__(self, name):
        return getattr(self.transport.solver, name)

    def solve(self, url, proxy):
        transport = self.transport
        if transport.solve_budget is not None and not transport.solve_budget.claim():
            raise _SolveBudgetExhausted()
        self.started = True
        transport.solves += 1
        transport.solved = True
        return transport.solver.solve(url, proxy)


class HubTransport:
    def __init__(
        self,
        domains,
        *,
        provider="auto",
        timeout=35,
        hub=None,
        solver=None,
        max_solves=1,
        max_body_bytes=16 * 1024 * 1024,
        solve_budget=None,
    ):
        self.domains = tuple(domains)
        self.provider = provider
        self.timeout = timeout
        if type(max_body_bytes) is not int or not 1 <= max_body_bytes <= 256 * 1024 * 1024:
            raise ValueError("invalid_response_byte_limit")
        self.max_body_bytes = max_body_bytes
        self.last_headers = {}
        self.hub = hub or VPNHubClient()
        self.route = None
        self.http = None
        self.deadline = 0
        self.solver = solver
        self.max_solves = max_solves
        self.solve_budget = solve_budget
        self.solves = 0
        self.solved = False
        self.claim_seconds = 600 if solver else 120
        self.maintenance_wait_seconds = 600

    def _open(self):
        if (
            self.route
            and self.http is not None
            and time.monotonic() + self.timeout + 15 < self.deadline
        ):
            return
        self.close()
        domains = session_domains(self.domains, solver=self.solver)
        try:
            route = self.hub.acquire(
                provider=self.provider,
                ttl_seconds=900,
                allowed_domains=domains,
                external=bool(self.solver),
                wait_seconds=15,
                maintenance_wait_seconds=self.maintenance_wait_seconds,
            )
            if (
                not isinstance(route, dict)
                or not isinstance(route.get("lease_id"), str)
                or not route["lease_id"]
            ):
                raise ValueError("missing_hub_lease_identity")
            self.route = route
        except VPNHubMaintenanceTimeout:
            # Only this pre-resource boundary is safe to return to a durable queue.
            raise HubMaintenance() from None
        except Exception as exc:
            if isinstance(exc, HTTPError):
                raise
            # An interrupted/invalid acquisition response may already have issued a lease.
            # Do not turn a new queue attempt into an automatic replay of that POST.
            raise HTTPFailure(
                "Hub lease acquisition outcome unknown", blocked=True, permanent=True
            ) from None
        remaining = min(900, float(self.route.get("expires_at", time.time() + 900)) - time.time())
        self.deadline = time.monotonic() + remaining
        self.solved = False
        try:
            self.http = requests.Session(
                impersonate="chrome",
                trust_env=False,
                proxies={scheme: self.route["local_proxy_url"] for scheme in ("http", "https")},
            )
        except BaseException:
            self.close()
            raise

    @telemetry.http_request
    def get(self, url, *, _solution_retry=False, headers=None):
        validate_url(url, self.domains)
        if not _solution_retry:
            telemetry.stage("получение маршрута")
            self._open()
        self._before_http_request()
        telemetry.stage("HTTP-запрос")
        deadline = (
            min(time.monotonic() + REQUEST_DEADLINE_SECONDS, self.deadline)
            if self.route
            else time.monotonic() + REQUEST_DEADLINE_SECONDS
        )
        for redirect in range(6):
            if redirect:
                self._before_http_request()
            # Redirects are checked before following them. Hub enforces the
            # same domain boundary independently at the proxy.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise HTTPFailure("Request exceeded total time limit")
            with closing(
                self.http.get(
                    url,
                    timeout=min(self.timeout, remaining),
                    allow_redirects=False,
                    stream=True,
                    **({"headers": headers} if headers is not None else {}),
                )
            ) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    target = response.headers.get("Location")
                    if not target:
                        raise HTTPFailure("Redirect has no Location", permanent=True)
                    url = validate_url(urljoin(url, target), self.domains)
                    continue
                chunks, size = [], 0
                for chunk in response.iter_content(chunk_size=65536):
                    if time.monotonic() > deadline:
                        raise HTTPFailure("Response exceeded total time limit")
                    size += len(chunk)
                    if size > self.max_body_bytes:
                        raise HTTPFailure("Response exceeds byte limit", permanent=True)
                    chunks.append(chunk)
                body = b"".join(chunks)
                status = response.status_code
                self.last_headers = dict(response.headers)
                telemetry.http_response(status, url, len(body))
                telemetry.check("http_status", "200..299", status, passed=200 <= status < 300)
                markers = self._challenge_markers(body, response.headers)
                telemetry.check(
                    "browser_challenge",
                    "absent",
                    "present" if markers else "absent",
                    markers=markers,
                    passed=not markers,
                )
                if markers:
                    if (
                        self.solver is not None
                        and not self.solved
                        and self.solves < self.max_solves
                    ):
                        try:
                            telemetry.stage("решение browser challenge")
                            self._solve(url)
                        except HTTPFailure as exc:
                            exc.body, exc.status_code = body, status
                            raise
                        return self.get(url, _solution_retry=True, headers=headers)
                    raise HTTPFailure(
                        "Browser challenge",
                        body=body,
                        status_code=status,
                        blocked=True,
                        permanent=True,
                    )
                if status >= 400:
                    raise HTTPFailure(
                        "HTTP " + str(status),
                        body=body,
                        status_code=status,
                        blocked=status in (401, 403),
                        permanent=400 <= status < 500 and status not in (408, 429),
                    )
                if not 200 <= status < 300:
                    raise HTTPFailure(
                        "Unexpected HTTP " + str(status),
                        body=body,
                        status_code=status,
                        permanent=True,
                    )
                return body, status, url
        raise HTTPFailure("Too many redirects", permanent=True)

    def _before_http_request(self):
        """Optional owning scheduler admission, including redirects and solver retry."""

    @staticmethod
    def _challenge(body, headers):
        return bool(HubTransport._challenge_markers(body, headers))

    @staticmethod
    def _challenge_markers(body, headers):
        import re

        text = body[: 2 * 1024 * 1024].decode("utf-8", "replace").lower()
        title = re.search(r"<title[^>]*>(.*?)</title>", text, re.S)
        heading = title[1].strip() if title else ""
        markers = []
        if str(headers.get("cf-mitigated", "")).lower() == "challenge":
            markers.append("cf-mitigated=challenge")
        if heading in ("challenge - upwork", "just a moment...", "just a moment…"):
            markers.append("title=" + heading)
        markers.extend(
            marker
            for marker in (
                'id="px-captcha"',
                "id='px-captcha'",
                'id="captcha-container"',
                'id="challenge-running"',
                'id="challenge-form"',
            )
            if marker in text
        )
        return markers

    def _solve(self, url):
        from antibot_bypass import ManagedSession, SolverError

        submission = _BudgetedSolver(self)
        session = None
        try:
            with ManagedSession(
                submission,
                hub=self.hub,
                route=self.route,
                http=self.http,
                domains=self.domains,
                clock=time.monotonic,
                wall_clock=time.time,
            ) as session:
                session.deadline = min(session.deadline, self.deadline)
                session.solve(url)
                self.deadline = min(self.deadline, session.deadline)
        except _SolveBudgetExhausted:
            raise HTTPFailure("Browser challenge", blocked=True, permanent=True) from None
        except Exception as exc:
            # Route-observation I/O cannot duplicate a paid submission before
            # it started, or after a normalized ready result was returned.
            # The same exception inside an unsettled submit is still fatal.
            if (not submission.started or session is not None and session.ready) and (
                isinstance(exc, requests.exceptions.RequestException)
                or type(exc) is SolverError
                and str(exc) == "managed_ip_check_failed"
            ):
                raise HTTPFailure("Solver route network failure") from None
            if str(exc) == "managed_lease_too_short" and not submission.started:
                raise HTTPFailure(
                    "Not enough lease lifetime for solver", blocked=True, permanent=True
                ) from None
            messages = {
                "managed_external_endpoint_required": "External endpoint required for solver",
                "managed_ip_check_failed": "Cannot verify solver route IP",
                "managed_ip_changed": "Solver route IP changed",
            }
            if str(exc) in messages:
                raise HTTPFailure(messages[str(exc)], blocked=True, permanent=True) from None
            # Provider errors are sanitized by the client; never persist the
            # original exception or an HTTP request with API-key parameters.
            reason = type(exc).__name__
            if type(exc) is SolverError and str(exc) == "impulse_task_terminal_failure":
                reason += ": impulse_task_terminal_failure"
            provider_error = getattr(exc, "provider_error", None)
            if isinstance(provider_error, str) and provider_error in getattr(
                self.solver, "terminal_errors", ()
            ):
                reason += ": " + provider_error
            raise HTTPFailure("Solver failed: " + reason, blocked=True, permanent=True) from None

    def close(self):
        try:
            if self.http:
                self.http.close()
        finally:
            self.http = None
            if self.route:
                # DELETE of this exact lease is idempotent, including a lost
                # success reply followed by 404. Never replay acquisition here.
                for attempt in range(3):
                    try:
                        self.hub.release(self.route["lease_id"])
                    except TimeoutError:
                        if attempt == 2:
                            raise
                        time.sleep(0.2 * (attempt + 1))
                    else:
                        self.route = None
                        break

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
