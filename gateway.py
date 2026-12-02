"""Local HTTP API clients for Request Gateway (18890) and VPN Hub (18889).

Collectors talk to the gateway and route services strictly over local HTTP and
never import internal gateway, session-provider or solver modules.
"""

from contextlib import contextmanager
import http.client
import io
import ipaddress
import json
import math
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlsplit, urlunsplit
import uuid

DEFAULT_GATEWAY_URL = "http://127.0.0.1:18890"
DEFAULT_HUB_URL = "http://127.0.0.1:18889"
CHECK_BODY_LIMIT = 1024 * 1024

SITE_DOMAINS = {
    "fiverr": ("www.fiverr.com", "fiverr.com"),
    "upwork": ("www.upwork.com", "upwork.com"),
    "freelancehunt": ("freelancehunt.com",),
}


class RouteMaintenanceTimeout(TimeoutError):
    """No lease issued: keep queued work pending and retry later."""

    code = "hub_maintenance"


class RouteAcquisitionUnknown(TimeoutError):
    """Resume only this request_id; expiry never authorizes a replacement lease."""

    code = "lease_acquisition_outcome_unknown"

    def __init__(self, request_id):
        self.request_id = request_id
        super().__init__("vpn_hub_acquisition_result_unknown")


class GatewayError(RuntimeError):
    """Structured HTTP error returned by the Request Gateway API."""

    def __init__(self, status, code, *, retryable=None):
        self.status = status
        self.code = code
        self.retryable = status in (429, 502, 503, 504) if retryable is None else bool(retryable)
        super().__init__(f"{status} {code}")


def new_request_id():
    return f"{int(time.time() * 1000)}-{uuid.uuid4().hex}"


def _is_loopback_host(host):
    return host in (None, "", "127.0.0.1", "localhost", "::1")


def _is_ip_literal(host):
    try:
        ipaddress.ip_address(host)
        return True
    except (TypeError, ValueError):
        return False


def relocate_proxy_url(url, host):
    """Keep the lease proxy scheme, credentials and port, substituting only host."""
    if not isinstance(url, str) or not host:
        return url
    parts = urlsplit(url)
    if not parts.hostname or parts.hostname == host:
        return url
    userinfo, _, _ = parts.netloc.rpartition("@")
    address = f"{host}:{parts.port}" if parts.port else host
    return urlunsplit(parts._replace(netloc=f"{userinfo}@{address}" if userinfo else address))


def _relocate_container_proxy(url, api_url):
    """Rewrite a Docker-internal proxy host (e.g. 'routes') when calling over loopback."""
    if not isinstance(url, str):
        return url
    override = (os.environ.get("VPN_HUB_PROXY_HOST") or "").strip()
    if override:
        return relocate_proxy_url(url, override)
    api_host = urlsplit(api_url).hostname
    proxy_host = urlsplit(url).hostname
    if not proxy_host:
        return url
    if _is_loopback_host(api_host):
        if not _is_loopback_host(proxy_host) and not _is_ip_literal(proxy_host):
            return relocate_proxy_url(url, "127.0.0.1")
        return url
    return relocate_proxy_url(url, api_host)


def site_for_domains(domains):
    """Map platform HTTP domains to a Request Gateway site name, or None for route-only."""
    normalized = {str(domain).strip().lower().rstrip(".") for domain in (domains or ()) if domain}
    for site, base_domains in SITE_DOMAINS.items():
        if normalized.intersection(base_domains):
            return site
    return None


def extra_domains_for_site(site, domains):
    """Return allowed domains beyond the site's built-in domain set."""
    base = SITE_DOMAINS.get(site, ())
    extra = []
    for raw in domains or ():
        domain = str(raw).strip().lower().rstrip(".")
        if not domain:
            continue
        if any(domain == owned or domain.endswith("." + owned) for owned in base):
            continue
        if domain not in extra:
            extra.append(domain)
    return tuple(extra)


class GatewayClient:
    """HTTP client for the Request Gateway and Session Service (127.0.0.1:18890)."""

    def __init__(self, api_url=None, *, timeout=600):
        self.api_url = (
            api_url or os.environ.get("REQUEST_GATEWAY_URL") or DEFAULT_GATEWAY_URL
        ).rstrip("/")
        self.timeout = timeout
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _relocate_session(self, session):
        if isinstance(session, dict) and isinstance(session.get("proxy_url"), str):
            session = dict(session)
            session["proxy_url"] = _relocate_container_proxy(session["proxy_url"], self.api_url)
        return session

    def call(self, method, path, payload=None, *, timeout=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.api_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with self.opener.open(
                request, timeout=self.timeout if timeout is None else timeout
            ) as response:
                raw = response.read()
                return json.loads(raw or b"{}")
        except urllib.error.HTTPError as error:
            raw = error.read(16384)
            error.close()
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                body = {}
            code = body.get("error", "http_error") if isinstance(body, dict) else "http_error"
            retryable = body.get("retryable") if isinstance(body, dict) else None
            raise GatewayError(error.code, code, retryable=retryable) from None

    def health(self, *, timeout=5):
        return self.call("GET", "/v1/health", timeout=timeout)

    def sessions(self, *, timeout=10):
        return self.call("GET", "/v1/sessions", timeout=timeout)

    def fetch(self, url, *, key=None):
        query = {"url": url, **({"key": key} if key else {})}
        return self.call("GET", "/v1/fetch?" + urllib.parse.urlencode(query))

    def create_session(self, site, *, ttl_seconds=900, domains=()):
        ttl = max(600, min(3600, int(ttl_seconds)))
        payload = {"site": site, "ttl_seconds": ttl, "domains": list(domains)}
        session = self.call("POST", "/v1/sessions", payload)
        return self._relocate_session(session)

    def check_session(self, session_id, *, url, status, headers=None, body=""):
        if isinstance(body, (bytes, bytearray)):
            body = bytes(body[:CHECK_BODY_LIMIT]).decode("utf-8", "replace")
        result = self.call(
            "POST",
            f"/v1/sessions/{session_id}/check",
            {
                "url": url,
                "status": int(status),
                "headers": {str(k): str(v) for k, v in (headers or {}).items()},
                "body": (body or "")[:CHECK_BODY_LIMIT],
            },
        )
        if isinstance(result, dict) and isinstance(result.get("session"), dict):
            result = dict(result)
            result["session"] = self._relocate_session(result["session"])
        return result

    def close_session(self, session_id, *, timeout=15):
        try:
            return self.call("DELETE", f"/v1/sessions/{session_id}", timeout=timeout)
        except GatewayError as error:
            if error.status == 404:
                return {"closed": False}
            raise


class RouteClient:
    """Direct HTTP API client for VPN Hub routes (127.0.0.1:18889)."""

    new_request_id = staticmethod(new_request_id)

    def __init__(self, api_url=None):
        self.api_url = (api_url or os.environ.get("VPN_HUB_URL") or DEFAULT_HUB_URL).rstrip("/")
        host = urlsplit(self.api_url).hostname
        self.proxy_host = None if _is_loopback_host(host) else host
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _relocate(self, value):
        if self.proxy_host is None:
            return value
        if isinstance(value, dict):
            return {
                key: (
                    relocate_proxy_url(item, self.proxy_host)
                    if key in ("local_proxy_url", "proxy_url") and isinstance(item, str)
                    else self._relocate(item)
                )
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [self._relocate(item) for item in value]
        return value

    def call(self, method, path, payload=None, *, timeout=50):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.api_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        with self.opener.open(request, timeout=timeout) as response:
            return self._relocate(json.load(response))

    def status(self):
        return self.call("GET", "/v1/status")

    def maintenance(self):
        return self.call("GET", "/v1/maintenance", timeout=5)

    def acquire(
        self,
        provider="auto",
        ttl_seconds=900,
        external=False,
        allowed_domains=(),
        wait_seconds=60,
        maintenance_wait_seconds=600,
        *,
        request_id=None,
        recovery_wait_seconds=600,
        exclude=(),
    ):
        request_id = self.new_request_id() if request_id is None else request_id
        if not math.isfinite(recovery_wait_seconds) or recovery_wait_seconds < 0:
            raise ValueError("invalid_recovery_wait_seconds")
        payload = {
            "provider": provider,
            "ttl_seconds": ttl_seconds,
            "external": external,
            "allowed_domains": list(allowed_domains),
            "request_id": request_id,
        }
        if exclude:
            payload["exclude"] = sorted(set(exclude))
        deadline = time.monotonic() + wait_seconds
        maintenance_deadline = None
        recovery_deadline = None
        recovery_delay = 1
        uncertain = False
        while True:
            if (
                uncertain
                and recovery_deadline is not None
                and time.monotonic() >= recovery_deadline
            ):
                raise RouteAcquisitionUnknown(request_id) from None
            maintenance = False
            recover = False
            retry_after = 1.0
            try:
                result = self.call("POST", "/v1/lease-requests", payload)
                if (
                    isinstance(result, dict)
                    and result.get("request_id") == request_id
                    and isinstance(result.get("lease_id"), str)
                    and result["lease_id"]
                ):
                    return result
                recover = True
            except urllib.error.HTTPError as exc:
                exc.request_id = request_id
                if exc.code in (500, 502, 504):
                    recover = True
                elif exc.code == 503:
                    try:
                        raw = exc.read(16384)
                    except (OSError, http.client.HTTPException):
                        recover = True
                    else:
                        error_code = None
                        try:
                            error_code = json.loads(raw).get("error")
                            maintenance = error_code == "hub_maintenance"
                        except (ValueError, AttributeError):
                            pass
                        if not maintenance:
                            exc.close()
                            failure = urllib.error.HTTPError(
                                exc.url, exc.code, exc.msg, exc.headers, io.BytesIO(raw)
                            )
                            failure.request_id = request_id
                            if error_code not in (
                                "no_healthy_provider",
                                "external_bridge_unavailable",
                            ):
                                raise failure from None
                            uncertain = False
                            recovery_deadline, recovery_delay = None, 1
                            now = time.monotonic()
                            if now >= deadline:
                                raise failure from None
                            try:
                                delay = max(
                                    0.1, min(30.0, float(exc.headers.get("Retry-After", 1)))
                                )
                            except (TypeError, ValueError):
                                delay = 1.0
                            time.sleep(min(delay, deadline - now))
                            if time.monotonic() >= deadline:
                                raise failure from None
                            continue
                        uncertain = False
                        recovery_deadline, recovery_delay = None, 1
                        try:
                            retry_after = max(
                                0.1, min(30.0, float(exc.headers.get("Retry-After", 5)))
                            )
                        except (TypeError, ValueError):
                            retry_after = 5.0
                elif exc.code != 429 or time.monotonic() >= deadline:
                    raise
                else:
                    uncertain = False
                    recovery_deadline, recovery_delay = None, 1
                exc.close()
            except urllib.error.URLError as exc:
                if isinstance(exc.reason, ConnectionRefusedError) and not uncertain:
                    maintenance = True
                else:
                    recover = True
            except (OSError, http.client.HTTPException, json.JSONDecodeError):
                recover = True
            if recover:
                uncertain = True
                now = time.monotonic()
                if recovery_deadline is None:
                    recovery_deadline = now + recovery_wait_seconds
                if now >= recovery_deadline:
                    raise RouteAcquisitionUnknown(request_id) from None
                time.sleep(min(recovery_delay, recovery_deadline - now))
                recovery_delay = min(30, recovery_delay * 2)
            elif maintenance:
                now = time.monotonic()
                if maintenance_deadline is None:
                    maintenance_deadline = now + max(0, maintenance_wait_seconds)
                if now >= maintenance_deadline:
                    raise RouteMaintenanceTimeout("vpn_hub_maintenance_wait_expired")
                started = time.monotonic()
                time.sleep(min(retry_after, maintenance_deadline - now))
                deadline += time.monotonic() - started
            else:
                time.sleep(min(1, max(0, deadline - time.monotonic())))

    def release(self, lease_id):
        try:
            return self.call("DELETE", "/v1/leases/" + lease_id, timeout=15)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            exc.close()
            return {"released": False}

    @contextmanager
    def session(self, **kwargs):
        route = self.acquire(**kwargs)
        try:
            yield route
        finally:
            self.release(route["lease_id"])
