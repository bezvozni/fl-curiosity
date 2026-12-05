"""Discovery shots: one page = fetch it, parse it, return gigs and follow-ups.

The caller (runs/fiverr_discover.py or a collector) chooses what to fetch next; a shot
never recurses, retries, switches source or opens a database.
"""

from .fetch.discovery import MAX_BYTES, Fetch
from .parsing.external import parse_external
from .parsing.listing import parse_listing
from .parsing.related import parse_related
from .parsing.seller import parse_seller
from .parsing.sitemap import parse_sitemap
from .urls import category_listing_url, gig_url, search_url, seller_url, sitemap_url


def shot_sitemap(url, *, fetch):
    address, _ = sitemap_url(url)
    body, effective = fetch(address)
    return parse_sitemap(body, effective)


def shot_category(url, *, fetch):
    body, effective = fetch(category_listing_url(url))
    return parse_listing(body, effective, source="category")


def shot_search(url, *, fetch):
    body, effective = fetch(search_url(url))
    return parse_listing(body, effective, source="search")


def shot_seller(url, *, fetch):
    body, effective = fetch(seller_url(url))
    return parse_seller(body, effective)


def shot_related(url, *, fetch):
    body, effective = fetch(gig_url(url))
    return parse_related(body, effective)


class FiverrDiscovery:
    """Six discovery calls over one fetcher. One caller or worker owns an instance."""

    def __init__(self, *, fetch=None, max_bytes=MAX_BYTES):
        self.fetch = Fetch(fetch, max_bytes=max_bytes)

    def sitemap(self, url):
        return shot_sitemap(url, fetch=self.fetch)

    def category(self, url):
        return shot_category(url, fetch=self.fetch)

    def seller(self, url):
        return shot_seller(url, fetch=self.fetch)

    def search(self, url):
        return shot_search(url, fetch=self.fetch)

    def related(self, url):
        return shot_related(url, fetch=self.fetch)

    def external(self, items, *, source="provided-results"):
        return parse_external(items, source=source)
