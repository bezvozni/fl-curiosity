"""HTTP transport over Request Gateway (127.0.0.1:18890); never direct Hub or direct fallback."""

from contextlib import closing
from html.parser import HTMLParser
from http.client import HTTPException
import io
import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit

from curl_cffi import requests

from . import telemetry
from .gateway import (
    GatewayClient,
    GatewayError,
    RouteMaintenanceTimeout,
    can_gateway_fetch,
    extra_domains_for_site,
    site_for_domains,
)
from .model import BlockedError, ParseError

REQUEST_DEADLINE_SECONDS = 70
SOLVER_TIMEOUT_SECONDS = 240
GATEWAY_MAX_ATTEMPTS = 3


class HubMaintenance(TimeoutError):
    """Pre-resource acquisition only: no lease, resource GET or solver submission."""

    retry_after_seconds = 5
    reason = "hub_maintenance"

    def __init__(self, detail=None):
        super().__init__(self.reason)
        # The specific pre-resource cause; reason stays stable for queue callers.
        self.detail = detail


class HubLeaseUnavailable(HubMaintenance):
    """Explicit, known API rejection with no surviving lease or resource request."""

    reason = "hub_lease_temporarily_unavailable"


# Known completed outcomes, or preflight rejection before any paid submission.
RETRYABLE_CHALLENGES = frozenset(
    {
        "Browser challenge",
        "Not enough lease lifetime for solver",
        "Solver failed: ResourceSessionError before submission",
        "Solver failed: SolverError: ERROR_CAPTCHA_UNSOLVABLE",
        "Solver failed: SolverError: ERROR_NO_SLOT_AVAILABLE",
        "Solver failed: SolverError: ERROR_PROXY_CONNECTION_FAILED",
        "Solver route network failure",
    }
)
LEASE_OUTCOME_UNKNOWN = "Hub lease acquisition outcome unknown"


def outcome_unknown(text):
    """A solver failure or a lease whose outcome is unknown: a CAPTCHA may have been paid.

    Ars, 2026-12-06 (ADR-0007): the sums are pennies, so such a page is retried later like
    any other failure instead of being blocked until someone checks the payment.
    """
    return isinstance(text, str) and (
        text == LEASE_OUTCOME_UNKNOWN or text.startswith("Solver failed:")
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


BINARY_MEDIA_TYPES = ("image/", "video/", "audio/", "application/pdf", "application/octet-stream")


def _binary_media(headers):
    """True when the response declares a binary media body."""
    for name, value in (headers or {}).items():
        if isinstance(name, str) and name.lower() == "content-type" and isinstance(value, str):
            return value.split(";")[0].strip().lower().startswith(BINARY_MEDIA_TYPES)
    return False


class _ProtectionHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_title = False
        self.in_script = False
        self.in_style = False
        self.title_parts = []
        self.text_parts = []
        self.ids = set()
        self.script_ids = set()

    def handle_starttag(self, tag, attrs):
        name = tag.lower()
        attr_map = {str(k).lower(): v for k, v in attrs if k}
        elem_id = attr_map.get("id")
        if isinstance(elem_id, str) and elem_id:
            self.ids.add(elem_id.lower())
            if name == "script":
                self.script_ids.add(elem_id.lower())
        if name == "title":
            self.in_title = True
        elif name == "script":
            self.in_script = True
        elif name == "style":
            self.in_style = True

    def handle_endtag(self, tag):
        name = tag.lower()
        if name == "title":
            self.in_title = False
        elif name == "script":
            self.in_script = False
        elif name == "style":
            self.in_style = False

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)
        elif not self.in_script and not self.in_style:
            self.text_parts.append(data)


def classify_protection(body, headers, *, url=None, status=200):
    """Local classifier for offline checks and injected test doubles."""
    if status in (200, 206) and _binary_media(headers):
        return None
    for name, value in (headers or {}).items():
        if (
            isinstance(name, str)
            and name.lower() == "cf-mitigated"
            and isinstance(value, str)
            and "challenge" in value.lower()
        ):
            return "challenge"
    if isinstance(body, (bytes, bytearray)):
        text = bytes(body[: 256 * 1024]).decode("utf-8", "replace")
    elif isinstance(body, str):
        text = body[: 256 * 1024]
    else:
        return None
    parser = _ProtectionHTML()
    try:
        parser.feed(text)
    except AssertionError:
        return None
    title = " ".join("".join(parser.title_parts).split()).lower()
    visible = " ".join("".join(parser.text_parts).split()).lower()
    if (
        status == 403
        and title == "attention required! | cloudflare"
        and "cf-error-details" in parser.ids
        and "you have been blocked" in visible
    ):
        return "blocked"
    if title == "access denied" or title.startswith("access denied"):
        return "blocked"
    if (
        title in ("challenge - upwork", "just a moment...", "just a moment\u2026")
        or title.startswith(("just a moment", "verify you are human"))
        or parser.ids.intersection(
            (
                "px-captcha",
                "captcha-container",
                "challenge-running",
                "challenge-form",
                "cf-challenge-running",
            )
        )
    ):
        return "challenge"
    if "perseus-initial-props" not in parser.script_ids and any(
        marker in visible
        for marker in ("press & hold", "complete the task", "it needs a human touch")
    ):
        return "challenge"
    return None


def _apply_session_state(http, state):
    user_agent = state.get("user_agent")
    if isinstance(user_agent, str) and user_agent:
        http.headers["User-Agent"] = user_agent
    for cookie in state.get("cookies") or ():
        if not isinstance(cookie, dict):
            continue
        name = cookie.get("name")
        value = cookie.get("value")
        if isinstance(name, str) and name and isinstance(value, str):
            http.cookies.set(
                name,
                value,
                domain=cookie.get("domain") or "",
                path=cookie.get("path") or "/",
            )


class HubTransport:
    """Collector HTTP transport backed exclusively by Request Gateway (127.0.0.1:18890).

    By default, plain GET requests on recognized sites use GET /v1/fetch.
    Callers that need custom request headers (Range, X-Requested-With), extra
    CDN/media domains, or one pinned session across multiple steps pass
    ``use_session=True`` to use POST /v1/sessions on the same gateway.
    An explicit ``hub`` parameter is accepted only for legacy test doubles.
    """

    def __init__(
        self,
        domains,
        *,
        provider="auto",
        timeout=35,
        hub=None,
        gateway=None,
        site=None,
        use_session=False,
        solver=None,
        solve_challenges=False,
        max_body_bytes=16 * 1024 * 1024,
        ttl_seconds=900,
    ):
        self.domains = tuple(domains)
        if type(ttl_seconds) is not int or not 60 <= ttl_seconds <= 3600:
            raise ValueError("invalid_lease_ttl")
        self.ttl_seconds = ttl_seconds
        self.provider = provider
        self.timeout = timeout
        if type(max_body_bytes) is not int or not 1 <= max_body_bytes <= 256 * 1024 * 1024:
            raise ValueError("invalid_response_byte_limit")
        self.max_body_bytes = max_body_bytes
        self.last_headers = {}
        self.solver = solver
        self.solve_challenges = bool(solve_challenges or solver is not None)
        self.site = site or site_for_domains(self.domains)
        self.use_session = bool(use_session)
        self.hub = hub
        self.gateway = (
            gateway if gateway is not None else (None if hub is not None else GatewayClient())
        )
        self.gateway_session = None
        self.route = None
        self.http = None
        self.deadline = 0
        self.solves = 0
        self.solved = False
        self.maintenance_wait_seconds = 600
        self._challenge_response = None
        self._challenge_headers = None

    def _load_gateway_session(self, session):
        if (
            not isinstance(session, dict)
            or not isinstance(session.get("session_id"), str)
            or not session["session_id"]
            or not isinstance(session.get("proxy_url"), str)
            or not session["proxy_url"]
        ):
            raise ValueError("invalid_gateway_session")
        old_http = self.http
        self.http = None
        if old_http is not None:
            try:
                old_http.close()
            except Exception:
                pass
        expires_at = float(session.get("expires_at") or (time.time() + self.ttl_seconds))
        self.gateway_session = session
        self.route = {
            "lease_id": session["session_id"],
            "provider": session.get("route"),
            "local_proxy_url": session["proxy_url"],
            "expires_at": expires_at,
            "session_report": {"exit_ip": session.get("exit_ip")},
            "gateway_session": True,
        }
        remaining = min(self.ttl_seconds, max(0.0, expires_at - time.time()))
        self.deadline = time.monotonic() + remaining
        self.solved = bool(session.get("solved_at_issue"))
        try:
            http = requests.Session(
                impersonate="chrome",
                trust_env=False,
                proxies={scheme: session["proxy_url"] for scheme in ("http", "https")},
            )
            _apply_session_state(http, session)
            self.http = http
        except BaseException:
            self.close()
            raise

    def _open_gateway_session(self):
        if self.site is None:
            raise HTTPFailure("Gateway site unknown for domains", blocked=False, permanent=True)
        headroom = self.timeout + 15
        if (
            self.gateway_session is not None
            and self.http is not None
            and time.monotonic() + headroom < self.deadline
        ):
            return
        self.close()
        extra_domains = extra_domains_for_site(self.site, self.domains)
        try:
            session = self.gateway.create_session(
                self.site,
                ttl_seconds=max(600, min(3600, self.ttl_seconds)),
                domains=extra_domains,
            )
        except GatewayError as exc:
            if exc.code in ("shutting_down", "hub_maintenance"):
                raise HubMaintenance(exc.code) from None
            if exc.status == 503 or exc.retryable:
                raise HubLeaseUnavailable(exc.code) from None
            raise HTTPFailure(
                "Gateway session error: " + str(exc.code), blocked=True, permanent=True
            ) from None
        except URLError as exc:
            if isinstance(exc.reason, ConnectionRefusedError):
                raise HubMaintenance("gateway_unavailable") from None
            raise HubLeaseUnavailable("gateway_network_error") from None
        except (TimeoutError, HTTPException, OSError):
            raise HubLeaseUnavailable("gateway_timeout") from None
        try:
            if session.get("solved_at_issue"):
                self.solves += 1
            self._load_gateway_session(session)
        except ValueError:
            raise HTTPFailure(LEASE_OUTCOME_UNKNOWN) from None

    def _open_injected_hub(self):
        headroom = self.timeout + 15
        if self.route and self.http is not None and time.monotonic() + headroom < self.deadline:
            return
        self.close()
        try:
            route = self.hub.acquire(
                provider=self.provider,
                ttl_seconds=self.ttl_seconds,
                allowed_domains=self.domains,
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
        except RouteMaintenanceTimeout as exc:
            detail = str(exc)
            raise HubMaintenance(detail if detail.replace("_", "").isalnum() else None) from None
        except Exception as exc:
            if isinstance(exc, HTTPError) and exc.code in (409, 410):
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
            raise HTTPFailure(LEASE_OUTCOME_UNKNOWN) from None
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

    def _open(self):
        if self.gateway is not None:
            self._open_gateway_session()
        else:
            self._open_injected_hub()

    def _drop_local_gateway_session(self):
        old_http = self.http
        self.http = None
        self.route = None
        self.gateway_session = None
        self.deadline = 0
        if old_http is not None:
            try:
                old_http.close()
            except Exception:
                pass

    def _get_via_gateway_fetch(self, url):
        telemetry.stage("запрос через шлюз")
        try:
            page = self.gateway.fetch(url)
        except GatewayError as exc:
            if exc.code in ("shutting_down", "hub_maintenance"):
                raise HubMaintenance(exc.code) from None
            if exc.status in (502, 503) or exc.retryable:
                raise HubLeaseUnavailable(exc.code) from None
            raise HTTPFailure(
                "Gateway fetch error: " + str(exc.code), blocked=False, permanent=True
            ) from None
        except URLError as exc:
            if isinstance(exc.reason, ConnectionRefusedError):
                raise HubMaintenance("gateway_unavailable") from None
            raise HubLeaseUnavailable("gateway_network_error") from None
        except (TimeoutError, HTTPException, OSError):
            raise HubLeaseUnavailable("gateway_timeout") from None
        if not isinstance(page, dict) or type(page.get("status")) is not int:
            raise HubLeaseUnavailable("invalid_gateway_fetch_response")
        effective = validate_url(page.get("url") or url, self.domains)
        if "content" in page and isinstance(page["content"], (bytes, bytearray)):
            body = bytes(page["content"])
        else:
            body = (page.get("text") or "").encode("utf-8")
        if len(body) > self.max_body_bytes:
            raise HTTPFailure("Response exceeds byte limit", permanent=True)
        status = page["status"]
        headers = dict(page.get("headers") or {})
        self.last_headers = headers
        self.route = {
            "lease_id": page.get("route") or "gateway",
            "provider": page.get("route"),
            "session_report": {"exit_ip": page.get("exit_ip")},
            "gateway_fetch": True,
        }
        if page.get("solved"):
            self.solves += 1
            self.solved = True
        telemetry.http_response(status, effective, len(body))
        telemetry.check("http_status", "200..299", status, passed=200 <= status < 300)
        telemetry.check("browser_challenge", "absent", "absent", markers=[], passed=True)
        self._validate_status(body, status)
        return body, status, effective

    def _get_via_gateway_session(self, url, *, headers=None):
        last_capture = (None, 0)
        for _ in range(GATEWAY_MAX_ATTEMPTS):
            telemetry.stage("получение сессии шлюза")
            self._open()
            session_id = self.gateway_session["session_id"]
            body, status, effective = self._fetch(url, headers=headers)
            last_capture = (body, status)
            if status in (200, 206) and _binary_media(self.last_headers):
                return body, status, effective
            telemetry.stage("проверка ответа шлюзом")
            try:
                result = self.gateway.check_session(
                    session_id,
                    url=effective,
                    status=status,
                    headers=self.last_headers,
                    body=body,
                )
            except GatewayError as exc:
                if exc.status == 404:
                    self._drop_local_gateway_session()
                    continue
                if exc.code in ("shutting_down", "hub_maintenance"):
                    raise HubMaintenance(exc.code) from None
                if exc.status == 503 or exc.retryable:
                    raise HubLeaseUnavailable(exc.code) from None
                raise HTTPFailure(
                    "Gateway check error: " + str(exc.code),
                    body=body,
                    status_code=status,
                    blocked=True,
                    permanent=True,
                ) from None
            except (URLError, TimeoutError, HTTPException, OSError):
                raise HubLeaseUnavailable("gateway_check_network_error") from None
            action = result.get("action") if isinstance(result, dict) else None
            if action == "continue" and result.get("reason") != "solved":
                self._validate_status(body, status)
                return body, status, effective
            if action == "continue":
                self.solves += 1
                self.solved = True
                _apply_session_state(self.http, result)
                continue
            if action == "replaced":
                new_session = result.get("session")
                if isinstance(new_session, dict) and new_session.get("solved_at_issue"):
                    self.solves += 1
                try:
                    self._load_gateway_session(new_session)
                except ValueError:
                    self._drop_local_gateway_session()
                    raise HubLeaseUnavailable("invalid_replacement_session") from None
                continue
            if action == "closed":
                self._drop_local_gateway_session()
                code = result.get("error") or "session_closed"
                if result.get("retryable", True):
                    raise HubLeaseUnavailable(str(code)) from None
                raise HTTPFailure(
                    "Gateway session closed: " + str(code),
                    body=body,
                    status_code=status,
                    blocked=True,
                    permanent=True,
                ) from None
            self._drop_local_gateway_session()
            raise HubLeaseUnavailable("invalid_gateway_check_response")
        body, status = last_capture
        self.close()
        raise HTTPFailure(
            "Browser challenge", body=body, status_code=status, blocked=True, permanent=True
        )

    @telemetry.http_request
    def get(self, url, *, headers=None):
        validate_url(url, self.domains)
        if self.gateway is not None:
            if not self.use_session and headers is None and can_gateway_fetch(url):
                return self._get_via_gateway_fetch(url)
            return self._get_via_gateway_session(url, headers=headers)
        telemetry.stage("получение маршрута")
        self._open()
        body, status, effective = self._fetch(url, headers=headers)
        if self._challenge(body, self.last_headers, url=effective, status=status):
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
        return classify_protection(body, headers, url=url, status=status)

    @staticmethod
    def _challenge(body, headers, *, url=None, status=200):
        return HubTransport._protection(body, headers, url=url, status=status) == "challenge"

    def close(self):
        try:
            if self.http:
                self.http.close()
        finally:
            self.http = None
            if self.gateway_session is not None and self.gateway is not None:
                session_id = self.gateway_session["session_id"]
                for attempt in range(3):
                    try:
                        self.gateway.close_session(session_id)
                    except (TimeoutError, URLError, HTTPException, OSError):
                        if attempt == 2:
                            route, self.route = self.route, None
                            self.gateway_session = None
                            telemetry.stage("закрытие сессии без ответа шлюза")
                            if route is not None:
                                self._release_unconfirmed(route)
                            break
                        time.sleep(0.2 * (attempt + 1))
                    else:
                        self.route = None
                        self.gateway_session = None
                        break
            elif self.route and self.hub is not None:
                for attempt in range(3):
                    try:
                        self.hub.release(self.route["lease_id"])
                    except TimeoutError:
                        if attempt == 2:
                            route, self.route = self.route, None
                            telemetry.stage("освобождение lease без ответа Hub")
                            self._release_unconfirmed(route)
                            break
                        time.sleep(0.2 * (attempt + 1))
                    else:
                        self.route = None
                        break
            else:
                self.route = None
                self.gateway_session = None

    def _release_unconfirmed(self, route):
        """Hook for a lease Hub may still hold until its expires_at."""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
