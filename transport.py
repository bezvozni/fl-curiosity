"""HTTP session bound to one existing Hub lease; never direct fallback."""

import time
import io
import json
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from contextlib import closing
from urllib.parse import urljoin, urlsplit

from curl_cffi import requests

from session_provider import (
    HTTPResourceAdapter,
    VPNHubClient,
    VPNHubMaintenanceTimeout,
    session_domains,
)
from . import telemetry
from .model import BlockedError, ParseError

REQUEST_DEADLINE_SECONDS = 70
# Default managed solver budget before the solver object exists (see solvers.py).
SOLVER_TIMEOUT_SECONDS = 240


class HubMaintenance(TimeoutError):
    """Pre-resource acquisition only: no lease, resource GET or solver submission."""

    retry_after_seconds = 5
    reason = "hub_maintenance"

    def __init__(self, detail=None):
        super().__init__(self.reason)
        # The specific pre-resource cause, such as a route-selection outcome; reason stays stable.
        self.detail = detail


class HubLeaseUnavailable(HubMaintenance):
    """Explicit, known API rejection with no surviving lease or resource request."""

    reason = "hub_lease_temporarily_unavailable"


# Known completed outcomes, or preflight rejection before any paid submission.
# Unknown solver/payment outcomes must never enter this retry set.
RETRYABLE_CHALLENGES = frozenset(
    {
        "Browser challenge",
        # This preflight fails before a paid task is submitted.
        # The transport has closed before the normal monitor pause.
        "Not enough lease lifetime for solver",
        "Solver failed: ResourceSessionError before submission",
        "Solver failed: SolverError: ERROR_CAPTCHA_UNSOLVABLE",
        "Solver failed: SolverError: ERROR_NO_SLOT_AVAILABLE",
        "Solver failed: SolverError: ERROR_PROXY_CONNECTION_FAILED",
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


class _CapturedResponse:
    """An already bounded, closed response; no second HTTP body is read."""

    def __init__(self, capture):
        self.content, self.status_code, self.url, self.headers = capture

    @property
    def text(self):
        return self.content[: 2 * 1024 * 1024].decode("utf-8", "replace")

    def close(self):
        pass


class _ParserResourceAdapter(HTTPResourceAdapter):
    """Let the common resource workflow validate the parser's bounded captures."""

    def __init__(self, transport, url, capture, headers):
        self.transport = transport
        self.request_url = url
        self.initial_capture = capture
        self.capture = capture
        self.request_headers = headers
        self.session = None
        self.failure = None
        self.challenge_detected = capture is not None and transport._challenge(
            capture[0], capture[3], url=capture[2], status=capture[1]
        )
        # A fragment is not part of an HTTP request or the solver's target.
        target = urlsplit(url)._replace(fragment="").geturl()
        super().__init__(
            target,
            accept=self._accept,
            acceptance_seconds=900,
            domains=transport.domains,
            timeout=transport.timeout,
            clock=time.time,
            monotonic_clock=time.monotonic,
        )

    def _get(self, context, url):
        if url != self.target_url:
            return super()._get(context, url)
        if self.session is not None:
            # The common workflow may have shortened the lease to a solution's
            # lifetime before this target check. The byte reader uses that bound.
            self.transport.deadline = min(
                self.transport.deadline,
                time.monotonic() + self.session.operation_remaining_seconds,
            )
        if self.initial_capture is not None:
            self.capture, self.initial_capture = self.initial_capture, None
        else:
            try:
                body, status, effective = self.transport._fetch(
                    self.request_url, headers=self.request_headers
                )
            except HTTPFailure as error:
                self.failure = error
                raise
            except ParseError as error:
                self.failure = HTTPFailure(str(error), permanent=True)
                raise self.failure from None
            except requests.exceptions.RequestException:
                # This is a read-only target GET, never a vendor submission.
                self.failure = HTTPFailure("Solver route network failure")
                raise self.failure from None
            self.capture = (body, status, effective, dict(self.transport.last_headers))
        return _CapturedResponse(self.capture)

    def _accept(self, response):
        challenge = self.transport._challenge(
            response.content, response.headers, url=response.url, status=response.status_code
        )
        if not challenge:
            try:
                self.transport._validate_response(
                    response.content, response.status_code, response.headers, response.url
                )
            except HTTPFailure as error:
                self.failure = error
        result = {
            "accepted": not challenge and self.failure is None,
            "reason": "challenge" if challenge else None,
            "expires_at": time.time() + max(0, self.transport.deadline - time.monotonic()),
        }
        if challenge and isinstance(response.content, (bytes, bytearray)):
            # Some solvers (CapSolver) need the challenge page itself.
            result["challenge_html"] = bytes(response.content[: 1024 * 1024]).decode(
                "utf-8", "replace"
            )
        return result

    def managed_options(self, context):
        return {**super().managed_options(context), "solver": self.transport.solver}


BINARY_MEDIA_TYPES = ("image/", "video/", "audio/", "application/pdf", "application/octet-stream")


def _binary_media(headers):
    """True when the response declares a binary media body."""
    for name, value in (headers or {}).items():
        if isinstance(name, str) and name.lower() == "content-type" and isinstance(value, str):
            return value.split(";")[0].strip().lower().startswith(BINARY_MEDIA_TYPES)
    return False


class HubTransport:
    def __init__(
        self,
        domains,
        *,
        provider="auto",
        timeout=35,
        hub=None,
        solver=None,
        solve_challenges=False,
        max_body_bytes=16 * 1024 * 1024,
        ttl_seconds=900,
    ):
        self.domains = tuple(domains)
        # Requested lease lifetime. Hub may grant less (for example an
        # external tunnel expiry); the granted expires_at always wins.
        if type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 3600:
            raise ValueError("invalid_lease_ttl")
        self.ttl_seconds = ttl_seconds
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
        self.solve_challenges = bool(solve_challenges or solver is not None)
        self.solves = 0
        self.solved = False
        self.claim_seconds = 600 if self.solve_challenges else 120
        self.maintenance_wait_seconds = 600
        self._challenge_response = None
        self._challenge_headers = None

    def _open(self):
        headroom = self.timeout + 15
        if self.solve_challenges:
            # A reused lease must still fit a whole managed solve; otherwise every
            # lease ended with a refused solve and a wasted challenged request.
            headroom += getattr(self.solver, "timeout", SOLVER_TIMEOUT_SECONDS) + 80
        if self.route and self.http is not None and time.monotonic() + headroom < self.deadline:
            return
        self.close()
        domains = session_domains(
            self.domains, solver=self.solver, solve_challenges=self.solve_challenges
        )
        try:
            route = self.hub.acquire(
                provider=self.provider,
                ttl_seconds=self.ttl_seconds,
                allowed_domains=domains,
                external=self.solve_challenges,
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
        except VPNHubMaintenanceTimeout as exc:
            # Only this pre-resource boundary is safe to return to a durable queue.
            detail = str(exc)
            raise HubMaintenance(detail if detail.replace("_", "").isalnum() else None) from None
        except Exception as exc:
            if isinstance(exc, HTTPError) and exc.code in (409, 410):
                # The Hub rejected this request ID. A queue retry would use a new ID.
                exc.close()
            elif isinstance(exc, HTTPError):
                if exc.code in (429, 503):
                    raw = exc.read(16384)
                    try:
                        payload = json.loads(raw)
                    except ValueError:
                        payload = None
                    known = (
                        isinstance(payload, dict)
                        and set(payload) == {"error"}
                        and isinstance(payload["error"], str)
                        and (exc.code, payload["error"])
                        in {
                            (429, "pool_busy"),
                            (429, "duplicate_busy_exit"),
                            (429, "domain_ip_busy"),
                            (503, "no_healthy_provider"),
                            (503, "external_bridge_unavailable"),
                            (503, "egress_changed_since_discovery"),
                            (503, "vpn_session_expired"),
                            (503, "exit_probe_failed"),
                        }
                    )
                    preserved = HTTPError(exc.url, exc.code, exc.msg, exc.headers, io.BytesIO(raw))
                    exc.close()
                    if known:
                        preserved.close()
                        raise HubLeaseUnavailable() from None
                    raise preserved from None
                raise
            # An interrupted/invalid acquisition response may already have issued a lease.
            # Do not turn a new queue attempt into an automatic replay of that POST.
            raise HTTPFailure(
                "Hub lease acquisition outcome unknown", blocked=True, permanent=True
            ) from None
        remaining = min(
            self.ttl_seconds,
            float(self.route.get("expires_at", time.time() + self.ttl_seconds)) - time.time(),
        )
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
    def get(self, url, *, headers=None):
        validate_url(url, self.domains)
        telemetry.stage("получение маршрута")
        self._open()
        body, status, effective = self._fetch(url, headers=headers)
        if self._challenge(body, self.last_headers, url=effective, status=status):
            if self.solve_challenges and not self.solved:
                self._challenge_response = (body, status, effective, dict(self.last_headers))
                self._challenge_headers = headers
                try:
                    telemetry.stage("решение browser challenge")
                    return self._solve(effective)
                except HTTPFailure as error:
                    if error.body is None and not getattr(error, "_resource_target_failure", False):
                        error.body, error.status_code = body, status
                    raise
                finally:
                    self._challenge_response = self._challenge_headers = None
            raise HTTPFailure(
                "Browser challenge", body=body, status_code=status, blocked=True, permanent=True
            )
        self._validate_response(body, status, self.last_headers, effective)
        return body, status, effective

    def _fetch(self, url, *, headers=None):
        """Read one bounded target response, including admitted redirects, without solving."""
        validate_url(url, self.domains)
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
                markers = (
                    ["challenge"]
                    if self._challenge(body, response.headers, url=url, status=status)
                    else []
                )
                telemetry.check(
                    "browser_challenge",
                    "absent",
                    "present" if markers else "absent",
                    markers=markers,
                    passed=not markers,
                )
                return body, status, url
        raise HTTPFailure("Too many redirects", permanent=True)

    def _validate_response(self, body, status, headers, url):
        self._validate_status(body, status)
        if self._protection(body, headers, url=url, status=status) == "blocked":
            raise HTTPFailure(
                "Target access denied", body=body, status_code=status, blocked=True, permanent=True
            )

    @staticmethod
    def _validate_status(body, status):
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
                "Unexpected HTTP " + str(status), body=body, status_code=status, permanent=True
            )

    def _before_http_request(self):
        """Optional owning scheduler admission, including redirects and solver retry."""

    @staticmethod
    def _protection(body, headers, *, url=None, status=200):
        # A successful binary file is not an HTML challenge page. Feeding video or
        # image bytes to the HTML classifier can raise AssertionError ("<![" in
        # the data) after the whole body was already received.
        if status in (200, 206) and _binary_media(headers):
            return None
        from session_provider import classify_challenge

        return classify_challenge(url, status, headers, body)

    @staticmethod
    def _challenge(body, headers, *, url=None, status=200):
        return HubTransport._protection(body, headers, url=url, status=status) == "challenge"

    def _solve(self, url):
        from session_provider import (
            ResourceSession,
            ResourceSessionError,
            SolverError,
            create_solver,
        )

        session = None
        adapter = None
        try:
            if self.solver is None:
                self.solver = create_solver(url, allowed_domains=self.domains)
            adapter = _ParserResourceAdapter(
                self, url, self._challenge_response, self._challenge_headers
            )
            session = ResourceSession(
                urlsplit(url).hostname,
                adapter=adapter,
                hub=self.hub,
                route=self.route,
                context=self.http,
                solve_challenges=True,
                max_remaining_seconds=max(0, self.deadline - time.monotonic()),
                clock=time.monotonic,
                wall_clock=time.time,
            )
            adapter.session = session
            with session:
                self.deadline = min(self.deadline, time.monotonic() + session.remaining_seconds)
                return adapter.capture[:3]
        except Exception as error:
            if adapter is not None and adapter.failure is not None:
                # Only this adapter's own bounded read/status failure may retain
                # its response. A vendor HTTPFailure is never trusted here.
                adapter.failure._resource_target_failure = True
                raise adapter.failure from None
            if (
                isinstance(error, ResourceSessionError)
                and str(error) == "resource_target_rejected"
                and adapter is not None
                and adapter.capture is not None
            ):
                body, status, effective, headers = adapter.capture
                if self._challenge(body, headers, url=effective, status=status):
                    raise HTTPFailure(
                        "Browser challenge",
                        body=body,
                        status_code=status,
                        blocked=True,
                        permanent=True,
                    ) from None
                try:
                    self._validate_response(body, status, headers, effective)
                except HTTPFailure as failure:
                    failure._resource_target_failure = True
                    raise failure from None
            attempted = session is not None and session.challenge_status["attempted"]
            ready = session is not None and session.challenge_status["solver_ready"]
            # Route-observation I/O cannot duplicate a paid submission before
            # it started, or after a normalized ready result was returned.
            # The same exception inside an unsettled submit is still fatal.
            if (not attempted or ready) and (
                isinstance(error, requests.exceptions.RequestException)
                or isinstance(error, (TimeoutError, URLError, HTTPException))
                and not isinstance(error, HTTPError)
                or isinstance(error, HTTPError)
                and error.code in (408, 429, 500, 502, 503, 504)
                or type(error) is SolverError
                and str(error) == "managed_ip_check_failed"
                or isinstance(error, ResourceSessionError)
                and str(error) == "resource_adapter_observe_ip_failed"
            ):
                if isinstance(error, HTTPError):
                    error.close()
                raise HTTPFailure("Solver route network failure") from None
            if str(error) == "managed_lease_too_short" and not attempted:
                raise HTTPFailure(
                    "Not enough lease lifetime for solver", blocked=True, permanent=True
                ) from None
            if isinstance(error, ResourceSessionError) and not attempted:
                # No paid submission started: a later independent attempt is safe.
                raise HTTPFailure(
                    "Solver failed: ResourceSessionError before submission",
                    blocked=True,
                    permanent=True,
                ) from None
            messages = {
                "managed_external_endpoint_required": "External endpoint required for solver",
                "resource_external_endpoint_required": "External endpoint required for solver",
                "managed_ip_check_failed": "Cannot verify solver route IP",
                "managed_ip_changed": "Solver route IP changed",
                "resource_ip_changed": "Solver route IP changed",
                "resource_route_changed": "Solver route IP changed",
            }
            if str(error) in messages:
                raise HTTPFailure(messages[str(error)], blocked=True, permanent=True) from None
            # Provider errors are sanitized by the client; never persist the
            # original exception or an HTTP request with API-key parameters.
            reason = type(error).__name__
            if type(error) is SolverError and str(error) == "impulse_task_terminal_failure":
                reason += ": impulse_task_terminal_failure"
            provider_error = getattr(error, "provider_error", None)
            if isinstance(provider_error, str) and provider_error in getattr(
                self.solver, "terminal_errors", ()
            ):
                reason += ": " + provider_error
            raise HTTPFailure("Solver failed: " + reason, blocked=True, permanent=True) from None
        finally:
            # The provider owns the submission boundary. Read its retained public
            # accounting even when validation failed or the handle was closed.
            if session is not None and session.challenge_status["attempted"]:
                self.solves += 1
                self.solved = True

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
                            # Hub did not answer three DELETEs of this exact lease.
                            # The lease ends by its own TTL; one slow Hub reply must
                            # not end the collector. Other release errors still raise.
                            route, self.route = self.route, None
                            telemetry.stage("освобождение lease без ответа Hub")
                            self._release_unconfirmed(route)
                            break
                        time.sleep(0.2 * (attempt + 1))
                    else:
                        self.route = None
                        break

    def _release_unconfirmed(self, route):
        """Hook for a lease Hub may still hold until its expires_at."""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
