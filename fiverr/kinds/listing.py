"""Category and search listings: the gigs of a page in order, the result count, next page.

One listing is a category or search path with its filters and sort (seller_language,
seller_location, filter=new or rating, ...). A listing page is an entity of its own
(listing_page, keyed by the listing URL with its page number): its version is the ordered
gig ids with the reported total, so a new version is written only when the order or the
count changed, and ranks of one filter group compare over time. A card only names its gig,
seller and categories; their data comes from their own pages.
Also the discovery call for the same pages (parse_listing -> DiscoveryResult).
"""

import json
from urllib.parse import parse_qsl, urlencode, urlsplit

from ...model import ParseError
from ...results import Ref, Seen
from ..db.core import saving
from ..discovery import DiscoveryResult, Followup, Gig, unique_gigs
from ...kind import Kind
from ..parsing.page import _decode, _listing
from ..parsing.page import parse as parse_page
from ..urls import category_listing_url, gig_url, page_url, search_url

IGNORED_QUERY = ("page", "offset", "ref_ctx_id", "source", "search_in")


def listing_key(url):
    """(listing_url, path, filters): the URL without page and tracking, filters sorted."""
    filters = sorted(
        (key, value)
        for key, value in parse_qsl(urlsplit(url).query, keep_blank_values=True)
        if key not in IGNORED_QUERY
    )
    path = urlsplit(page_url(url)).path
    address = "https://www.fiverr.com" + path + ("?" + urlencode(filters) if filters else "")
    return address, path, filters


def matches(url):
    path = urlsplit(url).path.rstrip("/")
    return (path.startswith("/categories/") and path != "/categories") or path in (
        "/search/gigs",
        "/search",
    )


def parse(body, url):
    """Cards in page order with their positions, the page size and the next page."""
    try:
        data, _, canonical = _decode(body)
        page = _listing(data, url, canonical)
    except ParseError:
        raise
    except ValueError as error:
        raise ParseError("fiverr_" + str(error)) from error
    query = dict(parse_qsl(urlsplit(url).query))
    number = int(query.get("page", "1"))
    pagination = (data.get("appData") or {}).get("pagination") or {}
    size = pagination.get("page_size", (data.get("listingAttributes") or {}).get("pageSize"))
    # The site's own result count, read from the page and not from a card: an empty filter
    # result keeps num_found 0 instead of "unknown".
    raw = data.get("rawListingData") or {}
    total = raw.get("num_found", pagination.get("total"))
    cards = []
    for record in page.records:
        for appearance in record.data["appearances"]:
            cards.append(
                {
                    "gig_id": int(record.id),
                    "url": record.url,
                    "title": record.title,
                    "position": appearance["position_on_page"],
                    "card": record.data["normalized"],
                    "source": appearance["source"],
                }
            )
    cards.sort(key=lambda card: card["position"])
    return {
        "url": url,
        "page": number,
        "page_size": size if type(size) is int and size > 0 else None,
        "reported_total": total if type(total) is int and total >= 0 else None,
        "has_more": any(item.kind == "listing" for item in page.followups),
        "cards": cards,
        "next": [item.url for item in page.followups if item.kind == "listing"],
        "details": [item.url for item in page.followups if item.kind == "detail"],
    }


LEVELS = ("category_id", "sub_category_id", "nested_sub_category_id")
NAMES = ("category", "subcategory", "nested_subcategory")


def page_key(data):
    """The listing URL (no tracking, filters sorted) with its page number."""
    address, _, _ = listing_key(data["url"])
    return address + ("&" if "?" in address else "?") + "page=" + str(data["page"])


def records(data):
    """The page's version (count, more pages) with its gigs in rank order; their categories."""
    key = page_key(data)
    address, path, filters = listing_key(data["url"])
    items = []
    ranks = []
    for position, card in enumerate(data["cards"], 1):
        gig_id = card["gig_id"]
        username = card["card"]["seller"].get("seller_name")
        username = username if isinstance(username, str) and username else None
        categories = card["card"]["categories"]
        parent = None
        for level, name in zip(LEVELS, NAMES):
            value = categories.get(level)
            if type(value) is not int or not value:
                continue
            items.append(
                Ref("category", {"category_id": value, "level": name, "parent_id": parent})
            )
            parent = value
        ranks.append({"position": position, "gig_id": gig_id, "seller_username": username})
    row = {
        "listing_url": address,
        "path": path,
        "filters": urlencode(filters) or None,
        "page": data["page"],
        "page_size": data["page_size"],
        "reported_total": data["reported_total"],
        "has_more": int(data["has_more"]),
    }
    items.append(Seen("listing_page", key, row, {"listing_page_gig": ranks}))
    return items


save = saving(records)


def leads_to(data):
    return [*data["next"], *data["details"]]


def complete(data):
    # A listing page is complete when it parsed; coverage of the listing is not claimed.
    return True


KIND = Kind("listing", "listing", matches, parse, save, leads_to, complete)


# Discovery: the same page as gigs and follow-ups, without a database.


def parse_listing(body, url, *, source):
    """source is "category" or "search"; it chooses the URL check and the follow-up method."""
    validator = category_listing_url if source == "category" else search_url
    url = validator(url)
    if isinstance(body, dict):
        body = json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
    page = parse_page(body, url, "listing")
    gigs = unique_gigs(
        Gig(gig_url(record.url), record.id, record.title, "canonical_listing_parser")
        for record in page.records
        if record.kind == "gig"
    )
    followups = tuple(
        Followup(source, validator(item.url)) for item in page.followups if item.kind == "listing"
    )
    return DiscoveryResult(
        source,
        url,
        gigs,
        followups,
        "more" if followups else "end",
        (
            "One listing page; ranking, filters and published pagination do not prove site coverage.",
        ),
    )
