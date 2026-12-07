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
from ...results import saving
from ..parsing.page import _decode
from ..urls import category_page, page_url
from .directory import filtered

FACETS = ("seller_location", "seller_language")


def matches(url):
    return category_page(url) is not None


def parse(body, url):
    address = category_page(url)
    data, _, canonical = _decode(body)
    if canonical and page_url(canonical) != address:
        raise ParseError("fiverr_category_url_mismatch")
    listing = data.get("rawListingData")
    total = listing.get("num_found") if isinstance(listing, dict) else None
    total = total if type(total) is int and total >= 0 else None
    facets = data.get("facets")
    if not isinstance(facets, dict):
        facets = {}
    # A facet is known only when the page lists it and every value reads as (id, count); an
    # empty list counts only when the category has no gigs at all. The filters of an unknown
    # facet are all requested: a zero is never guessed.
    known = []
    counts = {}
    for name in FACETS:
        items = facets.get(name)
        if not isinstance(items, list) or (not items and total != 0):
            continue
        values = {}
        for item in items:
            count = item.get("count") if isinstance(item, dict) else None
            if not isinstance(item.get("id") if isinstance(item, dict) else None, str):
                break
            if type(count) is not int or count < 0:
                break
            values[(name, item["id"])] = count
        else:
            known.append(name)
            counts.update(values)
    return {
        "url": address,
        "path": urlsplit(address).path,
        "facets": known,
        "facets_known": len(known) == len(FACETS),
        "gigs_total": total,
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


def wanted(data, url):
    """A filtered listing is worth a request: its facet is unknown or its count is above zero."""
    name, _, value = dict(parse_qsl(urlsplit(url).query))["ref"].partition(":")
    return name not in data["facets"] or gigs(data, name, value) > 0


def leads_to(data):
    """The filtered listings worth a request."""
    return [url for url in filtered(data["url"]) if wanted(data, url)]


def idle(data):
    """The filtered listings with no gigs now: already queued ones wait for the next count."""
    return [url for url in filtered(data["url"]) if not wanted(data, url)]


def complete(data):
    return data["facets_known"]


KIND = Kind("category", "listing", matches, parse, save, leads_to, complete)
