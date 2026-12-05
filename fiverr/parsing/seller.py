"""The gigs a seller profile declares in its gigsData, never review or navigation links."""

from ...model import ParseError
from ..urls import gig_url, seller_url
from .discovery import DiscoveryResult, Gig, decode, native_id, unique_gigs


def parse_seller(body, url):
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
        gigs.append(Gig(target, native_id(row.get("gig_id")), title, f"gigsData[{index}]"))
    limitations = [
        "Only gigsData published in this profile response; seller-wide exhaustion is not proven."
    ]
    count = seller.get("approvedGigsCount")
    if type(count) is int and count > len(gigs):
        limitations.append("approvedGigsCount exceeds the returned gigsData length.")
    return DiscoveryResult("seller", url, unique_gigs(gigs), limitations=tuple(limitations))
