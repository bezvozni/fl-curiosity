"""The /categories directory: every category, and the filtered listings to collect from it.

Ars, 2026-12-05: every category of the directory at every level that lists gigs, each with
five seller filters and two sorts, so the ranks of each filter group can be compared.
Single-segment paths (/categories/<vertical>) are landing pages without gigs and are left out.
Nothing of the directory itself is saved.
"""

from urllib.parse import urlencode, urlsplit

from ..db.core import saving
from ...kind import Kind
from ..parsing.page import parse as parse_page

FILTERS = (
    ("seller_language", "uk"),
    ("seller_language", "ru"),
    ("seller_location", "UA"),
    ("seller_location", "RU"),
    ("seller_location", "BY"),
)
SORTS = ("rating", "new")


def matches(url):
    return urlsplit(url).path.rstrip("/") == "/categories"


def parse(body, url):
    page = parse_page(body, url, "listing")
    return {"url": url, "listings": [item.url for item in page.followups]}


def records(data):
    return []


save = saving(records)


def filtered(category_url):
    """The category's first pages for every filter and sort; [] for a landing page."""
    parts = urlsplit(category_url)
    if len(parts.path.strip("/").split("/")) < 3:
        return []
    address = "https://www.fiverr.com" + parts.path.rstrip("/")
    # The native client puts an active filter into ref as key:value.
    return [
        address + "?" + urlencode({"ref": name + ":" + value, "filter": sort, "page": 1})
        for name, value in FILTERS
        for sort in SORTS
    ]


def leads_to(data):
    urls = []
    for category_url in sorted(set(data["listings"])):
        urls.extend(filtered(category_url))
    return urls


def complete(data):
    return bool(data["listings"])


KIND = Kind("directory", "listing", matches, parse, save, leads_to, complete)
