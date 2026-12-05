"""FiverrDiscovery: six discovery calls, one page or one list each, over one fetcher.

The caller (runs/fiverr_discover.py or a collector) chooses what to fetch next; a call never
recurses, retries, switches source or opens a database. One caller or worker owns an instance.
"""

from urllib.parse import parse_qsl, urlsplit

from ..gateway import GatewayClient
from ..model import ParseError
from ..transport import HTTPFailure
from .discovery import parse_external
from .kinds.gig import parse_related
from .kinds.listing import parse_listing
from .kinds.seller import parse_seller
from .kinds.sitemap import parse_sitemap
from .urls import category_listing_url, gig_url, public_url, search_url, seller_url, sitemap_url

# One Gateway GET: bounded body, no retry, no direct fallback.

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


class FiverrDiscovery:
    def __init__(self, *, fetch=None, max_bytes=MAX_BYTES):
        self.fetch = Fetch(fetch, max_bytes=max_bytes)

    def sitemap(self, url):
        address, _ = sitemap_url(url)
        body, effective = self.fetch(address)
        return parse_sitemap(body, effective)

    def category(self, url):
        body, effective = self.fetch(category_listing_url(url))
        return parse_listing(body, effective, source="category")

    def search(self, url):
        body, effective = self.fetch(search_url(url))
        return parse_listing(body, effective, source="search")

    def seller(self, url):
        body, effective = self.fetch(seller_url(url))
        return parse_seller(body, effective)

    def related(self, url):
        body, effective = self.fetch(gig_url(url))
        return parse_related(body, effective)

    def external(self, items, *, source="provided-results"):
        return parse_external(items, source=source)
