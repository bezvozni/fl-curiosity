"""Category and search listings: cards, positions (ranks per filter group), next page.

One listing is a category or search path with its filters and sort (seller_language,
seller_location, filter=new or rating, ...) and without the page number; its positions are
kept as a history in listing_positions, so ranks of one filter group compare over time.
Also the discovery call for the same pages (parse_listing -> DiscoveryResult).
"""

import json
from urllib.parse import parse_qsl, urlencode, urlsplit

from ...model import ParseError
from ...snapshots import encode
from ..db.core import category, gig_stub, seller_name, snapshot
from ..discovery import DiscoveryResult, Followup, Gig, unique_gigs
from ...kind import Kind
from ..parsing.page import _decode, _listing
from ..parsing.page import parse as parse_page
from ..urls import category_listing_url, gig_url, page_url, search_url

UPSERT_LISTING = """
INSERT INTO listings(listing_url,path,filters_json,first_seen_at,last_seen_at) VALUES(?,?,?,?,?)
ON CONFLICT(listing_url) DO UPDATE SET
    first_seen_at=min(listings.first_seen_at, excluded.first_seen_at),
    last_seen_at=max(listings.last_seen_at, excluded.last_seen_at)
"""

INSERT_PAGE = """
INSERT INTO listing_pages(listing_url,page,observed_at,cards,reported_total,has_more)
VALUES(?,?,?,?,?,?)
ON CONFLICT(listing_url,page,observed_at) DO NOTHING
"""

INSERT_POSITION = """
INSERT INTO listing_positions(listing_url,page,observed_at,position,rank,gig_id)
VALUES(?,?,?,?,?,?)
ON CONFLICT(listing_url,page,observed_at,position) DO NOTHING
"""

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


def save(db, data, observed_at):
    address, path, filters = listing_key(data["url"])
    db.execute(UPSERT_LISTING, (address, path, encode(filters), observed_at, observed_at))
    db.execute(
        INSERT_PAGE,
        (
            address,
            data["page"],
            observed_at,
            len(data["cards"]),
            data["reported_total"],
            int(data["has_more"]),
        ),
    )
    changed = 0
    for card in data["cards"]:
        seller = card["card"]["seller"]
        categories = card["card"]["categories"]
        username = seller.get("seller_name") if isinstance(seller.get("seller_name"), str) else None
        seller_id = seller.get("seller_id") if type(seller.get("seller_id")) is int else None
        seller_name(db, username, seller_id, observed_at)
        ids = [
            value if type(value) is int else None
            for value in (
                categories.get("category_id"),
                categories.get("sub_category_id"),
                categories.get("nested_sub_category_id"),
            )
        ]
        parent = None
        for level, value in zip(("categoryId", "subCategoryId", "nestedSubCategoryId"), ids):
            if value:
                category(db, value, parent, level, None, observed_at)
                parent = value
        gig_stub(
            db, card["gig_id"], card["url"], username, seller_id, card["title"], ids, observed_at
        )
        rank = None
        if data["page_size"]:
            rank = (data["page"] - 1) * data["page_size"] + card["position"]
        elif data["page"] == 1:
            rank = card["position"]
        db.execute(
            INSERT_POSITION,
            (address, data["page"], observed_at, card["position"], rank, card["gig_id"]),
        )
        card_data = {"title": card["title"], **card["card"], "source": card["source"]}
        card_data.pop("position_on_page", None)
        changed += snapshot(db, "gig_card", card["gig_id"], card_data, observed_at)
    return {"cards": len(data["cards"]), "card_snapshots": changed}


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
