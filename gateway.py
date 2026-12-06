"""The only network code of fl-curiosity: requests to the local Request Gateway (127.0.0.1:18890).

Three layers (Ars, 2026-12-06; docs/adr/0010-site-adapters.md):

1. the gateway (bezvozni/request-gateway, another chat owns it): network, sessions, protection,
   CAPTCHA, pauses and cooldowns; it knows nothing about a site's pages;
2. a site adapter, <site>/fetch.py: which URL to ask for and how (API, headers such as Range,
   Accept or X-Requested-With, media in parts); it calls fetch() below;
3. parsers and collectors: parse and save what their adapter returns; no network code.

fetch() is one POST /v1/fetch (the gateway always asks the site with GET): the gateway picks a
session of the site, solves what it has to and returns the page; request headers such as Range
are passed on. Things the gateway cannot do yet are stubs here, each named STUB with what the
gateway has to add (docs/gateway-requests.md); when the gateway has it, the stub goes.
"""

import atexit
import base64
from contextlib import closing
from dataclasses import dataclass, field
from http.client import HTTPException
import ipaddress
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlsplit, urlunsplit

from . import instance, telemetry

DEFAULT_GATEWAY_URL = "http://127.0.0.1:18890"
FETCH_TIMEOUT = 600
BUSY_PAUSE = 5


class GatewayBusy(Exception):
    """Nothing reached the site: the gateway is down, draining or has no free session now.

    The page waits a little and no attempt is spent on it.
    """

    retry_after_seconds = BUSY_PAUSE

    def __init__(self, code):
        super().__init__(code)
        self.code = code


class HTTPFailure(RuntimeError):
    """The site answered with an error, or the gateway gave up on this page for good."""

    def __init__(self, message, *, body=None, status_code=0, headers=None):
        super().__init__(message)
        self.body = body
        self.status_code = status_code
        self.headers = dict(headers or {})


@dataclass
class Response:
    status: int
    url: str
    body: bytes
    headers: dict = field(default_factory=dict)
    route: str = None

    def header(self, name):
        name = name.lower()
        for key, value in self.headers.items():
            if str(key).lower() == name:
                return value
        return None


def api_url():
    return (os.environ.get("REQUEST_GATEWAY_URL") or DEFAULT_GATEWAY_URL).rstrip("/")


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(method, path, payload=None, *, timeout=FETCH_TIMEOUT):
    """One gateway API call; gateway trouble is GatewayBusy, a final refusal HTTPFailure."""
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        api_url() + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json", "X-FL-Curiosity-Instance": instance.tag()},
    )
    try:
        with OPENER.open(request, timeout=timeout) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        with closing(error):
            raw = error.read(16384)
        try:
            answer = json.loads(raw or b"{}")
        except ValueError:
            answer = {}
        answer = answer if isinstance(answer, dict) else {}
        code = str(answer.get("error") or "http_" + str(error.code))
        # 503 (shutting_down, pool_busy, no route, session_ended): wait, no attempt spent.
        # 502 (request_failed:*, attempts_exhausted) and 400 (a bad request): the page failed
        # and waits for its retry like any failure.
        if error.code == 503:
            raise GatewayBusy(code) from None
        raise HTTPFailure("Gateway: " + code, status_code=0) from None
    except urllib.error.URLError as error:
        if isinstance(error.reason, ConnectionRefusedError):
            raise GatewayBusy("gateway_unavailable") from None
        raise GatewayBusy("gateway_network_error") from None
    except (TimeoutError, HTTPException, OSError, ValueError):
        raise GatewayBusy("gateway_no_answer") from None


def ready():
    """True when the gateway answers its health check and takes requests; no site is asked."""
    try:
        health = call("GET", "/v1/health", timeout=3)
    except (GatewayBusy, HTTPFailure):
        return False
    return isinstance(health, dict) and health.get("ok") is True and not health.get("draining")


def checked(status, url, body, headers, route=None):
    """A Response for 2xx; HTTPFailure with the page for anything else."""
    telemetry.check("http_status", "200..299", status, passed=200 <= status < 300)
    if not 200 <= status < 300:
        raise HTTPFailure("HTTP " + str(status), body=body, status_code=status, headers=headers)
    return Response(status=status, url=url, body=body, headers=headers, route=route)


@telemetry.http_request
def fetch(url, *, key=None, headers=None):
    """GET one page through the gateway; key pins consecutive requests to one gateway session.

    headers go to the site as they are (Range, Accept, X-Requested-With, ...); the gateway
    refuses Cookie, User-Agent and connection headers with 400 header_not_allowed.
    """
    telemetry.stage("запрос через шлюз")
    payload = {"url": url}
    if key:
        payload["key"] = key
    if headers:
        payload["headers"] = dict(headers)
    page = call("POST", "/v1/fetch", payload)
    if not isinstance(page, dict) or type(page.get("status")) is not int:
        raise GatewayBusy("invalid_gateway_answer")
    if "content_base64" in page:
        body = base64.b64decode(page["content_base64"])
    else:
        body = str(page.get("text") or "").encode("utf-8")
    answer_headers = dict(page.get("headers") or {})
    return checked(page["status"], page.get("url") or url, body, answer_headers, page.get("route"))


# --- STUB: a proxy for a tool that downloads by itself ------------------------------------
# yt-dlp fetches YouTube on its own, so it needs a proxy rather than /v1/fetch. Until the
# gateway offers one (gateway request 3 in docs/gateway-requests.md) it gets the proxy of a
# gateway session opened with the YouTube hosts. Sessions are closed when the process ends.

PROXIES = {}
PROXIES_LOCK = threading.Lock()


def session_proxy(site, *, domains=(), key=None):
    """STUB: a proxy URL of a gateway session for a tool that downloads by itself (yt-dlp)."""
    key = key or f"{site}:proxy:{threading.get_ident()}"
    with PROXIES_LOCK:
        current = PROXIES.get(key)
    if current is not None and current["expires"] - time.time() > 300:
        return current["proxy"]
    if current is not None:
        close_session(current["id"])
    answer = call(
        "POST", "/v1/sessions", {"site": site, "ttl_seconds": 900, "domains": list(domains)}
    )
    if not isinstance(answer, dict) or not answer.get("session_id"):
        raise GatewayBusy("invalid_gateway_session")
    created = {
        "id": answer["session_id"],
        "proxy": local_proxy(answer.get("proxy_url")),
        "expires": float(answer.get("expires_at") or time.time() + 900),
    }
    with PROXIES_LOCK:
        PROXIES[key] = created
    return created["proxy"]


def close_session(session_id):
    try:
        call("DELETE", f"/v1/sessions/{session_id}", timeout=15)
    except (GatewayBusy, HTTPFailure):
        pass


@atexit.register
def close_sessions():
    with PROXIES_LOCK:
        sessions = list(PROXIES.values())
        PROXIES.clear()
    for item in sessions:
        close_session(item["id"])


def local_proxy(url):
    """The gateway names its proxy by the Docker host 'routes'; from this machine it is 127.0.0.1."""
    if not isinstance(url, str) or not url:
        raise GatewayBusy("invalid_gateway_session")
    parts = urlsplit(url)
    host = (os.environ.get("REQUEST_GATEWAY_PROXY_HOST") or "").strip()
    if not host:
        api_host = urlsplit(api_url()).hostname
        if api_host not in LOOPBACK:
            host = api_host
        elif parts.hostname in LOOPBACK or ip_literal(parts.hostname):
            return url
        else:
            host = "127.0.0.1"
    if not parts.hostname or parts.hostname == host:
        return url
    userinfo, _, _ = parts.netloc.rpartition("@")
    address = f"{host}:{parts.port}" if parts.port else host
    return urlunsplit(parts._replace(netloc=f"{userinfo}@{address}" if userinfo else address))


LOOPBACK = (None, "", "127.0.0.1", "localhost", "::1")


def ip_literal(host):
    try:
        ipaddress.ip_address(host)
        return True
    except (TypeError, ValueError):
        return False


BINARY_TYPES = ("image/", "video/", "audio/", "application/pdf", "application/octet-stream")


def is_binary(headers):
    for name, value in (headers or {}).items():
        if str(name).lower() == "content-type" and isinstance(value, str):
            return value.split(";")[0].strip().lower().startswith(BINARY_TYPES)
    return False


# --- STUB: pauses between requests --------------------------------------------------------
# The gateway does not pace a site yet (gateway request 2; its issues #49 and #50). Until it
# does, an adapter keeps one minimum gap between the starts of its site's requests in this
# process. Remove with the gateway's pacing, not before.


class Pace:
    def __init__(self, seconds):
        self.seconds = seconds
        self.lock = threading.Lock()
        self.next_start = 0.0

    def wait(self):
        if not self.seconds:
            return
        with self.lock:
            now = time.monotonic()
            start = max(now, self.next_start)
            self.next_start = start + self.seconds
        if start > now:
            with telemetry.waiting("пауза между запросами", start - now):
                time.sleep(start - now)
