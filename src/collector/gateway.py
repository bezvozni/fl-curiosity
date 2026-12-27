"""The only network code of fl-curiosity: requests to the local Request Gateway (127.0.0.1:18890).

Three layers (docs/adr/0010-site-adapters.md):

1. the gateway (bezvozni/request-gateway, another chat owns it): network, sessions, protection,
   CAPTCHA, pauses and cooldowns; it knows nothing about a site's pages;
2. a site adapter, <site>/fetch.py: which URL to ask for and how (API, headers such as Range,
   Accept or X-Requested-With, media in parts); it calls fetch() below;
3. parsers and collectors: parse and save what their adapter returns; no network code.

fetch() is one POST /v1/fetch (the gateway always asks the site with GET): the gateway picks a
session of the site, solves what it has to and returns the page; request headers such as Range
are passed on. Every answer is one of three outcomes (gateway D-135, D-136):

- page (HTTP 200): the site answered; its status is ours to judge (403, 404, 5xx are pages too);
- unavailable (HTTP 503, or no gateway at all): GatewayBusy; wait retry_after and ask again,
  no attempt of the URL is spent. The wait holds for the asking worker, or for the whole
  process when the gateway is away or the site limits everybody (pause_left, ADR-0020); each 503 is written to UNAVAILABLE_LOG. 429, pauses and cooldowns are the gateway's: rate_limited
  comes here with one retry_after for every client of the site, so there are no pauses here;
- failed: HTTP 400 is a mistake in our request (GatewayRejected), HTTP 502 is a URL to retry
  later (HTTPFailure).

Protection is the gateway's too: a CAPTCHA or block page never comes as a page, so nothing here
or in a parser looks for one. If one does come, that is a gateway bug to report, not to work
around (docs/gateway-contract.md).
"""

import base64
from contextlib import closing
from dataclasses import dataclass, field
from http.client import HTTPException
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlsplit

from . import instance, paths

DEFAULT_GATEWAY_URL = "http://127.0.0.1:18890"
FETCH_TIMEOUT = 600
# The wait when an unavailable answer names no retry_after (or the gateway does not answer):
# it grows with each such answer in a row, 30 s, 60 s, 120 s, ... up to 5 min, and starts
# again after the next page (gateway, 2026-12-07: e.g. resource_target_rejected, no session
# the site accepts yet; the gateway cannot know when a route will pass).
BUSY_PAUSE = 30
BUSY_PAUSE_MAX = 300
# Each unavailable answer of the gateway, one JSON line: time UTC, error, retry_after, the
# gateway's HTTP code and its answer (the gateway asked for these to match them with its own
# events; no URL, no page body: a site's own 400 comes as a page and is never logged here).
UNAVAILABLE_LOG = paths.DATA_DIR / "gateway-unavailable.jsonl"
log = logging.getLogger("fl_curiosity.gateway")


class GatewayBusy(Exception):
    """Outcome unavailable: nothing reached the site (gateway down, pool busy, rate_limited).

    The page waits retry_after_seconds, the gateway's own figure when it gives one, and no
    attempt is spent on it.
    """

    def __init__(self, code, retry_after=None, *, answered=False):
        super().__init__(code)
        self.code = code
        self.retry_after = retry_after  # the gateway's own figure, None when it gave none
        self.retry_after_seconds = retry_after if retry_after is not None else BUSY_PAUSE
        # True for a real 503 answer of the gateway, False when it did not answer at all.
        self.answered = answered
        self.answer: dict | None = None  # the gateway's answer, when it gave one


class HTTPFailure(RuntimeError):
    """The site answered with an error, or the gateway gave up on this page for good."""

    def __init__(self, message, *, body=None, status_code=0, headers=None, url=None, code=None):
        super().__init__(message)
        # The gateway's own error code when it gave up on the page (status_code 0).
        self.code = code
        self.body = body
        self.status_code = status_code
        self.headers = dict(headers or {})
        # Where the answer came from after redirects, for the incident (None: no answer).
        self.url = url


class GatewayRejected(HTTPFailure):
    """Outcome failed with HTTP 400: our request is wrong (bad header, unknown site); a retry
    of the same request cannot help, the adapter has to be fixed."""


@dataclass
class Response:
    status: int
    url: str
    body: bytes
    headers: dict = field(default_factory=dict)
    route: str | None = None
    # The key's session moved (after a 429, CAPTCHA or block): cookies and tokens of earlier
    # steps are gone, so a chain that depends on them starts again.
    replaced: bool = False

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
    """One gateway API call: the answer, GatewayBusy (unavailable) or HTTPFailure (failed)."""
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
        raise refusal(error.code, answer if isinstance(answer, dict) else {}) from None
    except urllib.error.URLError as error:
        if isinstance(error.reason, ConnectionRefusedError):
            raise GatewayBusy("gateway_unavailable") from None
        raise GatewayBusy("gateway_network_error") from None
    except (TimeoutError, HTTPException, OSError, ValueError):
        raise GatewayBusy("gateway_no_answer") from None


def refusal(status, answer):
    """The exception for a gateway error {error, retryable, outcome, reason?, retry_after?}.

    Without outcome (an older gateway) 503 is unavailable and anything else failed.
    """
    code = str(answer.get("error") or "http_" + str(status))
    outcome = answer.get("outcome") or ("unavailable" if status == 503 else "failed")
    if outcome == "unavailable":
        retry_after = answer.get("retry_after")
        if type(retry_after) not in (int, float) or retry_after < 0:
            retry_after = None
        error = GatewayBusy(code, retry_after, answered=True)
        # For the 503 log: the gateway's own error answer (no page body is in it), cut short.
        # http_status is the gateway's own HTTP code; a "status" inside the answer is not it.
        error.answer = {**answer, "http_status": status}
        return error
    if status == 400:
        return GatewayRejected("Gateway rejected: " + code, status_code=0, code=code)
    return HTTPFailure("Gateway: " + code, status_code=0, code=code)


def ready():
    """True when the gateway answers its health check and takes requests; no site is asked."""
    try:
        health = call("GET", "/v1/health", timeout=3)
    except (GatewayBusy, HTTPFailure):
        return False
    return isinstance(health, dict) and health.get("ok") is True and not health.get("draining")


def checked(status, url, body, headers, route=None, replaced=False):
    """A Response for 2xx; HTTPFailure with the page for anything else."""
    if not 200 <= status < 300:
        raise HTTPFailure(
            "HTTP " + str(status), body=body, status_code=status, headers=headers, url=url
        )
    return Response(
        status=status, url=url, body=body, headers=headers, route=route, replaced=replaced
    )


# Answers that hold for every request: the gateway itself is away (as when it does not answer at
# all) or the site limits everybody. Any other unavailable answer is about one request: no new
# session could be opened for it, or one IP rests. The gateway may still have open sessions, and
# closes those nobody uses within 15 s, so the other workers go on (ADR-0020).
FOR_EVERYONE = ("shutting_down", "gateway_unavailable", "rate_limited")
PAUSE_LOCK = threading.Lock()
paused_until = 0.0
busy_in_row = 0


class Own(threading.local):
    """The pause of one worker thread after an answer about its own request."""

    paused_until = 0.0
    busy_in_row = 0


own = Own()


def pause_left():
    """Seconds until this thread may ask the gateway again; 0 when there is no pause."""
    with PAUSE_LOCK:
        return max(0.0, paused_until - time.time(), own.paused_until - time.time())


def pause(error):
    """Pause every worker, or only this one (FOR_EVERYONE); without the gateway's retry_after
    the pause grows (BUSY_PAUSE)."""
    if error.answered and error.code not in FOR_EVERYONE:
        pause_own(error)
        return
    global paused_until, busy_in_row
    with PAUSE_LOCK:
        now = time.time()
        if error.retry_after is None:
            if paused_until > now:
                # Another worker's answer of the same outage already set the pause: the
                # pause grows once per outage, not once per worker in flight (issue #141).
                error.retry_after_seconds = paused_until - now
                return
            error.retry_after_seconds = growing(busy_in_row)
            busy_in_row += 1
        if paused_until <= now:
            # One line per pause, not per worker that runs into it.
            log.warning(
                "gateway unavailable (%s): every worker waits %d s",
                error.code,
                error.retry_after_seconds,
            )
        paused_until = max(paused_until, now + error.retry_after_seconds)


def pause_own(error):
    """Pause this worker thread only."""
    if error.retry_after is None:
        error.retry_after_seconds = growing(own.busy_in_row)
        own.busy_in_row += 1
    own.paused_until = time.time() + error.retry_after_seconds
    log.warning(
        "gateway unavailable (%s): one worker waits %d s", error.code, error.retry_after_seconds
    )


def growing(in_row):
    """The pause after this many unavailable answers in a row without retry_after."""
    return min(BUSY_PAUSE_MAX, BUSY_PAUSE * 2**in_row)


def served():
    """A page came back: the next pause without retry_after starts short again."""
    global busy_in_row
    own.busy_in_row = 0
    with PAUSE_LOCK:
        busy_in_row = 0


def note_unavailable(url, error):
    """Append one line to UNAVAILABLE_LOG; a log that cannot be written changes nothing."""
    line = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "error": error.code,
        "retry_after": error.retry_after,
        "site": urlsplit(url).hostname,
    }
    answer = getattr(error, "answer", None) or {}
    line["http_status"] = answer.get("http_status")
    # The gateway's whole answer, cut short, to show it to its owner as it was.
    line["answer"] = json.dumps(answer, ensure_ascii=False)[:500]
    try:
        UNAVAILABLE_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(UNAVAILABLE_LOG, "a", encoding="utf-8") as log:
            log.write(json.dumps(line) + "\n")
    except OSError:
        pass


def fetch(url, *, key=None, headers=None):
    """GET one page through the gateway; key pins consecutive requests to one gateway session.

    headers go to the site as they are (Range, Accept, X-Requested-With, ...); the gateway
    refuses Cookie, User-Agent and connection headers with 400 header_not_allowed.
    """
    payload = {"url": url}
    if key:
        payload["key"] = key
    if headers:
        payload["headers"] = dict(headers)
    left = pause_left()
    if left > 0:
        raise GatewayBusy("gateway_paused", left)
    try:
        page = call("POST", "/v1/fetch", payload)
    except GatewayBusy as error:
        pause(error)
        if error.answered:
            note_unavailable(url, error)
        raise
    if not isinstance(page, dict) or type(page.get("status")) is not int:
        raise GatewayBusy("invalid_gateway_answer")
    served()
    if "content_base64" in page:
        body = base64.b64decode(page["content_base64"])
    else:
        body = str(page.get("text") or "").encode("utf-8")
    answer_headers = dict(page.get("headers") or {})
    return checked(
        page["status"],
        page.get("url") or url,
        body,
        answer_headers,
        page.get("route"),
        page.get("replaced") is True,
    )


BINARY_TYPES = ("image/", "video/", "audio/", "application/pdf", "application/octet-stream")


def is_binary(headers):
    for name, value in (headers or {}).items():
        if str(name).lower() == "content-type" and isinstance(value, str):
            return value.split(";")[0].strip().lower().startswith(BINARY_TYPES)
    return False
