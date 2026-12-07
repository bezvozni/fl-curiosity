"""A category's own page without filters: how many gigs its sellers have by country and language.

Ars, 2026-12-07: a filtered listing (seller_location UA, seller_language uk ...) that the site
answers with no gigs is a wasted request. The category's unfiltered page carries the site's own
counts (facets seller_location and seller_language, every value), so it is read first: it
queues only the filtered listings (directory.FILTERS x SORTS) whose count is above zero, and the
counts are saved (category_page, category_page_facet) as the market by seller country and
language. Without the counts the page queues every filtered listing, as before.
"""

from urllib.parse import parse_qsl, urlsplit

from ...kind import Kind
from ...model import ParseError
from ...results import Seen
from ..db.core import saving
from ..parsing.page import _decode
from ..urls import category_page, page_url
from .directory import FILTERS, SORTS, filtered

FACETS = ("seller_location", "seller_language")


def matches(url):
    return category_page(url) is not None


def parse(body, url):
    address = category_page(url)
    data, _, canonical = _decode(body)
    if canonical and page_url(canonical) != address:
        raise ParseError("fiverr_category_url_mismatch")
    facets = data.get("facets")
    if not isinstance(facets, dict):
        facets = {}
    # A facet the page lists (even with no values) is known; a missing one is not, and its
    # filters are still requested.
    known = [name for name in FACETS if isinstance(facets.get(name), list)]
    counts = {}
    for name in known:
        for item in facets[name]:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                count = item.get("count")
                if type(count) is int and count >= 0:
                    counts[(name, item["id"])] = count
    total = (data.get("rawListingData") or {}).get("num_found")
    return {
        "url": address,
        "path": urlsplit(address).path,
        "facets": known,
        "facets_known": len(known) == len(FACETS),
        "gigs_total": total if type(total) is int and total >= 0 else None,
        "counts": [
            {"facet": name, "value": value, "gigs": count}
            for (name, value), count in sorted(counts.items())
        ],
    }


def gigs(data, name, value):
    """Gigs of one filter value; the site lists a language in two cases (ru, RU)."""
    return sum(
        row["gigs"]
        for row in data["counts"]
        if row["facet"] == name and row["value"].casefold() == value.casefold()
    )


def records(data):
    row = {"gigs_total": data["gigs_total"], "facets_known": int(data["facets_known"])}
    return [Seen("category_page", data["path"], row, {"category_page_facet": data["counts"]})]


save = saving(records)


def leads_to(data):
    """The filtered listings worth a request: count above zero, or every one whose facet the
    page does not list."""
    urls = []
    wanted = {
        (name, value)
        for name, value in FILTERS
        if name not in data["facets"] or gigs(data, name, value) > 0
    }
    for url in filtered(data["url"]):
        name, _, value = dict(parse_qsl(urlsplit(url).query))["ref"].partition(":")
        if (name, value) in wanted:
            urls.append(url)
    return urls


def complete(data):
    return data["facets_known"]


KIND = Kind("category", "listing", matches, parse, save, leads_to, complete)
