"""The only network code of fl-curiosity: requests to the local Request Gateway (127.0.0.1:18890).

Three layers (Ars, 2026-12-06; docs/adr/0010-site-adapters.md):

1. the gateway (bezvozni/request-gateway, another chat owns it): network, sessions, protection,
   CAPTCHA, pauses and cooldowns; it knows nothing about a site's pages;
2. a site adapter, <site>/fetch.py: which URL to ask for and how (API, headers such as Range,
   Accept or X-Requested-With, media in parts); it calls fetch() below;
3. parsers and collectors: parse and save what their adapter returns; no network code.

fetch() is one GET /v1/fetch: the gateway picks a session of the site, solves what it has to and
returns the page. Things /v1/fetch cannot do yet are stubs here, each named STUB with what the
gateway has to add (docs/gateway-requests.md); when the gateway has it, the stub goes and the
adapters keep calling the same function.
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
CHECK_BODY_LIMIT = 1024 * 1024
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
        code = str(answer.get("error") or "http_error")
        retryable = answer.get("retryable")
        if retryable is None:
            retryable = error.code in (429, 502, 503, 504)
        if retryable:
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
def fetch(url, *, key=None):
    """GET one page through /v1/fetch; key pins consecutive requests to one gateway session."""
    telemetry.stage("запрос через шлюз")
    query = {"url": url, **({"key": key} if key else {})}
    page = call("GET", "/v1/fetch?" + urllib.parse.urlencode(query))
    if not isinstance(page, dict) or type(page.get("status")) is not int:
        raise GatewayBusy("invalid_gateway_answer")
    if "content_base64" in page:
        body = base64.b64decode(page["content_base64"])
    else:
        body = str(page.get("text") or "").encode("utf-8")
    headers = dict(page.get("headers") or {})
    return checked(page["status"], page.get("url") or url, body, headers, page.get("route"))


# --- STUB: request headers and hosts outside the gateway's sites ---------------------------
# /v1/fetch takes neither request headers nor a host outside the site's own domains (Fiverr's
# CDN fiverr-res.cloudinary.com, YouTube for Freelancehunt). Until it does (gateway request 1
# in docs/gateway-requests.md) such a GET goes through a gateway session: the gateway issues
# it with its proxy and cookies, this client sends the GET and asks the gateway to check the
# answer. One session per key; it is closed when its lease runs low or the process ends.


class Session:
    def __init__(self, site, domains):
        answer = call(
            "POST", "/v1/sessions", {"site": site, "ttl_seconds": 900, "domains": list(domains)}
        )
        self.site, self.domains = site, tuple(domains)
        self.lock = threading.Lock()
        self.http = None
        self.load(answer)

    def load(self, answer):
        from curl_cffi import requests

        if not isinstance(answer, dict) or not answer.get("session_id"):
            raise GatewayBusy("invalid_gateway_session")
        self.close_http()
        self.id = answer["session_id"]
        self.proxy = local_proxy(answer.get("proxy_url"))
        self.expires = float(answer.get("expires_at") or time.time() + 900)
        self.http = requests.Session(
            impersonate="chrome",
            trust_env=False,
            proxies={"http": self.proxy, "https": self.proxy},
        )
        self.cookies(answer)

    def cookies(self, answer):
        agent = answer.get("user_agent")
        if isinstance(agent, str) and agent:
            self.http.headers["User-Agent"] = agent
        for cookie in answer.get("cookies") or ():
            if isinstance(cookie, dict) and cookie.get("name") and cookie.get("value"):
                self.http.cookies.set(
                    cookie["name"],
                    cookie["value"],
                    domain=cookie.get("domain") or "",
                    path=cookie.get("path") or "/",
                )

    def fresh(self):
        return self.http is not None and self.expires - time.time() > 120

    def get(self, url, headers, max_bytes):
        for _ in range(3):
            try:
                response = self.http.get(
                    url, headers=headers or {}, timeout=60, allow_redirects=True, max_redirects=5
                )
            except Exception as error:
                raise GatewayBusy("session_request_failed:" + type(error).__name__) from None
            body = response.content
            if len(body) > max_bytes:
                raise HTTPFailure("Response exceeds byte limit", status_code=response.status_code)
            status, final, answer_headers = response.status_code, str(response.url), {}
            answer_headers.update(response.headers)
            if status in (200, 206) and is_binary(answer_headers):
                return checked(status, final, body, answer_headers, self.site)
            verdict = call(
                "POST",
                f"/v1/sessions/{self.id}/check",
                {
                    "url": final,
                    "status": status,
                    "headers": {str(k): str(v) for k, v in answer_headers.items()},
                    "body": body[:CHECK_BODY_LIMIT].decode("utf-8", "replace"),
                },
            )
            action = verdict.get("action") if isinstance(verdict, dict) else None
            if action == "continue" and verdict.get("reason") != "solved":
                return checked(status, final, body, answer_headers, self.site)
            if action == "continue":
                self.cookies(verdict)  # the gateway solved a CAPTCHA: ask again
            elif action == "replaced":
                self.load(verdict.get("session"))
            else:
                self.close_http()
                raise GatewayBusy(str((verdict or {}).get("error") or "session_closed"))
        raise HTTPFailure("Browser challenge", body=body, status_code=status)

    def close_http(self):
        if self.http is not None:
            try:
                self.http.close()
            except Exception:
                pass
        self.http = None

    def close(self):
        self.close_http()
        try:
            call("DELETE", f"/v1/sessions/{self.id}", timeout=15)
        except (GatewayBusy, HTTPFailure):
            pass


SESSIONS = {}
SESSIONS_LOCK = threading.Lock()


def session(site, key, domains):
    with SESSIONS_LOCK:
        current = SESSIONS.get(key)
        if current is not None and current.fresh():
            return current
        SESSIONS.pop(key, None)
    if current is not None:
        current.close()
    created = Session(site, domains)
    with SESSIONS_LOCK:
        SESSIONS[key] = created
    return created


@atexit.register
def close_sessions():
    with SESSIONS_LOCK:
        sessions = list(SESSIONS.values())
        SESSIONS.clear()
    for item in sessions:
        item.close()


@telemetry.http_request
def fetch_with_headers(site, url, *, headers=None, domains=(), key=None, max_bytes=None):
    """STUB of fetch() with request headers and extra hosts (gateway request 1)."""
    telemetry.stage("запрос через сессию шлюза")
    key = key or f"{site}:{threading.get_ident()}"
    current = session(site, key, domains)
    with current.lock:
        try:
            return current.get(url, headers, max_bytes or 256 * 1024 * 1024)
        except GatewayBusy:
            with SESSIONS_LOCK:
                if SESSIONS.get(key) is current:
                    SESSIONS.pop(key)
            current.close()
            raise


def session_proxy(site, *, domains=(), key=None):
    """STUB: a proxy URL of a gateway session for a tool that downloads by itself (yt-dlp)."""
    return session(site, key or f"{site}:proxy:{threading.get_ident()}", domains).proxy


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
# The gateway does not pace a site yet (gateway request 2). Until it does, an adapter keeps
# one minimum gap between the starts of its site's requests in this process.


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
