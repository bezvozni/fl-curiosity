"""Exactly one Request Gateway GET for a discovery call: bounded body, no retry, no direct fallback."""

from urllib.parse import parse_qsl, urlsplit

from ...gateway import GatewayClient
from ...model import ParseError
from ...transport import HTTPFailure
from ..urls import public_url

MAX_BYTES = 32 * 1024 * 1024


def query_values(url):
    """Each query key with its values in order: key order may change, value order may not."""
    values = {}
    for key, value in parse_qsl(urlsplit(url).query, keep_blank_values=True):
        values.setdefault(key, []).append(value)
    return values


class Fetch:
    """fetch(url) -> (body bytes, effective url). Injected `fetch` returns a Gateway-like dict."""

    def __init__(self, fetch=None, *, max_bytes=MAX_BYTES):
        if type(max_bytes) is not int or not 1 <= max_bytes <= 64 * 1024 * 1024:
            raise ValueError("invalid_discovery_byte_limit")
        self.max_bytes = max_bytes
        self.fetch = fetch if fetch is not None else GatewayClient().fetch

    def __call__(self, url):
        url = public_url(url)
        page = self.fetch(url)
        if not isinstance(page, dict) or type(page.get("status")) is not int:
            raise ParseError("discovery_invalid_gateway_response")
        body = page.get("content")
        if not isinstance(body, (bytes, bytearray)):
            text = page.get("text")
            if not isinstance(text, str):
                raise ParseError("discovery_missing_response_body")
            body = text.encode("utf-8")
        body = bytes(body)
        if len(body) > self.max_bytes:
            raise ParseError("discovery_response_too_large")
        status = page["status"]
        if not 200 <= status < 300:
            raise HTTPFailure(
                "HTTP " + str(status),
                body=body,
                status_code=status,
                blocked=status in (401, 403),
                permanent=400 <= status < 500 and status not in (408, 429),
            )
        effective = public_url(page.get("url") or url)
        if urlsplit(effective).path != urlsplit(url).path:
            raise ParseError("discovery_redirect_changed_resource")
        if query_values(effective) != query_values(url):
            raise ParseError("discovery_redirect_changed_query")
        return body, effective
