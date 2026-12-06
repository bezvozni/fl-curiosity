"""Seller profile: the seller's data and the gigs the profile declares in gigsData.

Each gig page leads here; the profile leads to its gigs and to the first page of all the
seller's reviews (kinds/reviews.py). Review and navigation links are never taken as gigs.
"""

from urllib.parse import urlsplit

from ...model import ParseError
from ..db.core import gig_stub, seller_data, seller_name
from ..discovery import DiscoveryResult, Gig, decode, native_id, unique_gigs
from ...kind import Kind
from ..urls import gig_url, seller_reviews_url, seller_url


def matches(url):
    try:
        seller_url(url)
    except ParseError:
        return False
    return True


def parse(body, url):
    url = seller_url(url)
    data = decode(body, url)
    seller = data.get("seller")
    rows = data.get("gigsData")
    if (
        not isinstance(seller, dict)
        or not isinstance(seller.get("user"), dict)
        or not seller["user"].get("id")
        or not isinstance(rows, list)
    ):
        raise ParseError("discovery_unknown_seller_schema")
    gigs = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ParseError("discovery_invalid_seller_gig")
        target = gig_url(row.get("gig_url"))
        if target.rsplit("/", 1)[0].casefold() != url.split("?", 1)[0].casefold():
            raise ParseError("discovery_seller_gig_owner_mismatch")
        title = row.get("title")
        if title is not None and not isinstance(title, str):
            raise ParseError("discovery_invalid_seller_gig_title")
        gigs.append(
            {
                "gig_id": native_id(row.get("gig_id")),
                "url": target,
                "title": title,
                "evidence": f"gigsData[{index}]",
            }
        )
    count = seller.get("approvedGigsCount")
    return {
        "url": url,
        "username": urlsplit(url).path.strip("/"),
        "seller_id": int(seller["user"]["id"]),
        "seller": seller,
        "gigs": gigs,
        "approved_gigs": count if type(count) is int else None,
    }


def save(db, data, observed_at):
    username, seller_id = data["username"], data["seller_id"]
    seller_name(db, username, seller_id, observed_at)
    changed = seller_data(db, username, seller_id, {"profile": data["seller"]}, observed_at)
    for gig in data["gigs"]:
        gig_stub(
            db,
            int(gig["gig_id"]),
            gig["url"],
            username,
            seller_id,
            gig["title"],
            (None, None, None),
            observed_at,
        )
    return {"seller_snapshot": int(changed), "gigs": len(data["gigs"])}


def leads_to(data):
    return [*(gig["url"] for gig in data["gigs"]), seller_reviews_url(data["seller_id"])]


def complete(data):
    return data["approved_gigs"] is None or data["approved_gigs"] <= len(data["gigs"])


KIND = Kind("seller", "detail", matches, parse, save, leads_to, complete)


# Discovery


def parse_seller(body, url):
    data = parse(body, url)
    gigs = [Gig(g["url"], g["gig_id"], g["title"], g["evidence"]) for g in data["gigs"]]
    limitations = [
        "Only gigsData published in this profile response; seller-wide exhaustion is not proven."
    ]
    if not complete(data):
        limitations.append("approvedGigsCount exceeds the returned gigsData length.")
    return DiscoveryResult("seller", data["url"], unique_gigs(gigs), limitations=tuple(limitations))
