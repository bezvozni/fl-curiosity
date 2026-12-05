"""Local HTTP API client for Request Gateway (127.0.0.1:18890).

Collectors talk strictly to the Request Gateway over local HTTP and never call
VPN Hub directly or import internal gateway, session-provider or solver modules.
"""

import base64
import ipaddress
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlsplit, urlunsplit

from . import instance

DEFAULT_GATEWAY_URL = "http://127.0.0.1:18890"
CHECK_BODY_LIMIT = 1024 * 1024

SITE_DOMAINS = {
    "fiverr": ("www.fiverr.com", "fiverr.com"),
    "upwork": ("www.upwork.com", "upwork.com"),
    "freelancehunt": ("freelancehunt.com",),
}


class RouteMaintenanceTimeout(TimeoutError):
    """Pre-request deferral when the gateway or its backend is temporarily unavailable."""

    code = "hub_maintenance"


class GatewayError(RuntimeError):
    """Structured HTTP error returned by the Request Gateway API."""

    def __init__(self, status, code, *, retryable=None):
        self.status = status
        self.code = code
        self.retryable = status in (429, 502, 503, 504) if retryable is None else bool(retryable)
        super().__init__(f"{status} {code}")


def _is_loopback_host(host):
    return host in (None, "", "127.0.0.1", "localhost", "::1")


def _is_ip_literal(host):
    try:
        ipaddress.ip_address(host)
        return True
    except (TypeError, ValueError):
        return False


def relocate_proxy_url(url, host):
    """Keep the session proxy scheme, credentials and port, substituting only host."""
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
    override = (os.environ.get("REQUEST_GATEWAY_PROXY_HOST") or "").strip()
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


def _domain_matches(host, base_domains):
    return any(host == owned or host.endswith("." + owned) for owned in base_domains)


def site_for_domains(domains):
    """Map platform HTTP domains to a Request Gateway site name, or None."""
    normalized = [str(domain).strip().lower().rstrip(".") for domain in (domains or ()) if domain]
    for site, base_domains in SITE_DOMAINS.items():
        if any(_domain_matches(domain, base_domains) for domain in normalized):
            return site
    return None


def can_gateway_fetch(url):
    """True when GET /v1/fetch recognizes the URL's host as one of the gateway's sites."""
    host = (urlsplit(url).hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    return any(_domain_matches(host, base_domains) for base_domains in SITE_DOMAINS.values())


def extra_domains_for_site(site, domains):
    """Return allowed domains beyond the site's built-in domain set."""
    base = SITE_DOMAINS.get(site, ())
    extra = []
    for raw in domains or ():
        domain = str(raw).strip().lower().rstrip(".")
        if not domain:
            continue
        if _domain_matches(domain, base):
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
            headers={
                "Content-Type": "application/json",
                "X-FL-Curiosity-Instance": instance.tag(),
            },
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
        """Fetch a page through GET /v1/fetch; decode base64 binary bodies to bytes."""
        query = {"url": url, **({"key": key} if key else {})}
        page = self.call("GET", "/v1/fetch?" + urllib.parse.urlencode(query))
        if isinstance(page, dict) and "content_base64" in page:
            page = dict(page)
            page["content"] = base64.b64decode(page.pop("content_base64"))
        return page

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
