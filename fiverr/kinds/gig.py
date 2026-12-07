"""Gig page: the gig, its seller block, categories, published reviews and media URLs.

Parsing uses the shared decoder and gig model in parsing/page.py (every Fiverr page carries
the same perseus JSON). Also the discovery call for related gigs on the same page.
"""

from ...model import ParseError
from ...results import Link, Seen
from ..db.core import saving
from ..discovery import (
    DiscoveryResult,
    Followup,
    Gig,
    decode,
    native_id,
    unique_gigs,
)
from ...kind import Kind
from ..parsing.page import _decode, _detail
from .reviews import review_records
from ..urls import gig_url, page_url, seller_of_gig


def matches(url):
    try:
        gig_url(url)
    except ParseError:
        return False
    return True


def parse(body, url):
    try:
        data, soup, canonical = _decode(body)
        if canonical and page_url(canonical) != page_url(url):
            raise ParseError("fiverr_gig_url_mismatch")
        page = _detail(data, url, soup)
    except ParseError:
        raise
    except ValueError as error:
        raise ParseError("fiverr_" + str(error)) from error
    record = page.records[0]
    projection = record.data["normalized"]
    return {
        "gig_id": int(record.id),
        "url": record.url,
        "title": record.title,
        "description": record.description,
        "seller": projection["seller"],
        "categories": projection["categories"],
        "packages": projection["packages"],
        "reviews": projection["reviews"],
        "media_references": projection["media_references"],
        "portfolio": projection.get("portfolio"),
        "all_reviews": False,
        "followups": [item.url for item in page.followups],
    }


def records(data):
    """The gig with its seller block, categories, published reviews and media links."""
    gig_id = data["gig_id"]
    seller = data["seller"]
    username = seller.get("username")
    items = []
    if username:
        items.append(Seen("seller", username))
        items.append(Link("gig", gig_id, "seller", "seller", username))
    for item in data["categories"]:
        items.append(
            Seen(
                "category",
                int(item["id"]),
                {"name": item["name"], "level": item["role"], "parent_id": item["parent_id"]},
            )
        )
        items.append(Link("gig", gig_id, item["role"], "category", int(item["id"])))
    gig = {key: data[key] for key in ("url", "title", "description", "packages", "portfolio")}
    gig["seller"] = seller
    gig["categories"] = data["categories"]
    gig["review_ids"] = [review["id"] for review in data["reviews"]]
    items.insert(0, Seen("gig", gig_id, gig))
    for review in data["reviews"]:
        items.extend(review_records(review, gig_id))
    for reference in data["media_references"]:
        if isinstance(reference.get("url"), str) and reference["url"]:
            items.append(
                Link("gig", gig_id, reference.get("scope") or "media", "file", reference["url"])
            )
    return items


save = saving(records)


def leads_to(data):
    # The seller's portfolio API routes and profile; the profile leads to all the seller's
    # reviews, so the reviews this page leaves out are collected from there.
    return [*data["followups"], seller_of_gig(data["url"])]


def complete(data):
    # Fiverr publishes only the first reviews on the gig page; the page itself is complete.
    return True


KIND = Kind("gig", "detail", matches, parse, save, leads_to, complete)


# Discovery: related gigs named on the gig page. A related gig without a URL keeps its native
# id and url=None; no slug is invented.


def parse_related(body, url):
    url = gig_url(url)
    data = decode(body, url)
    overview = data.get("overview")
    if not isinstance(overview, dict) or not isinstance(overview.get("gig"), dict):
        raise ParseError("discovery_unknown_gig_schema")
    own_id = native_id(overview["gig"].get("id"))
    gigs, followups, recognized = [], [], False
    other = data.get("otherGigs")
    if other is not None:
        if not isinstance(other, dict) or not isinstance(other.get("gigIds"), list):
            raise ParseError("discovery_unknown_other_gigs_schema")
        recognized = True
        for index, value in enumerate(other["gigIds"]):
            identity = native_id(value)
            if identity != own_id:
                gigs.append(Gig(None, identity, evidence=f"otherGigs.gigIds[{index}]"))
        if gigs:
            # The seller profile lists the same gigs with their URLs.
            followups.append(Followup("seller", seller_of_gig(url)))
    more = data.get("moreServices")
    if more is not None:
        if not isinstance(more, dict) or not isinstance(
            more.get("otherNestedSubCategoryGigs"), list
        ):
            raise ParseError("discovery_unknown_more_services_schema")
        recognized = True
        for index, row in enumerate(more["otherNestedSubCategoryGigs"]):
            if not isinstance(row, dict):
                raise ParseError("discovery_unknown_related_gig_schema")
            identity = native_id(row.get("gig_id", row.get("id")))
            address = row.get("gig_url", row.get("url"))
            target = gig_url(address) if address is not None else None
            if identity != own_id:
                gigs.append(
                    Gig(
                        target,
                        identity,
                        evidence=f"moreServices.otherNestedSubCategoryGigs[{index}]",
                    )
                )
    if not recognized:
        raise ParseError("discovery_related_blocks_missing")
    return DiscoveryResult(
        "related",
        url,
        unique_gigs(gigs),
        tuple(followups),
        "unknown",
        (
            "Only explicit otherGigs and moreServices references in this document.",
            "A missing URL stays null; runs may resolve native IDs from the seller shot.",
        ),
    )
