"""Gig page: the gig, its seller block, categories, published reviews and media URLs.

Parsing uses the shared decoder and gig model in parsing/page.py (every Fiverr page carries
the same perseus JSON). Also the discovery call for related gigs on the same page.
"""

from urllib.parse import urlsplit

from ...model import ParseError
from ...snapshots import content_hash, encode
from ..db.core import category, media_urls, seller_data, seller_name, snapshot
from ..discovery import (
    GIG_UNAVAILABLE,
    DiscoveryResult,
    Followup,
    Gig,
    decode,
    native_id,
    unique_gigs,
)
from ...kind import Kind
from ..parsing.page import _decode, _detail
from .reviews import save_review
from ..urls import gig_url, page_url, seller_of_gig

UPSERT_GIG = """
INSERT INTO gigs(gig_id,url,seller_username,seller_id,title,category_id,sub_category_id,
    nested_sub_category_id,data_json,content_hash,first_seen_at,detail_observed_at,last_seen_at)
VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(gig_id) DO UPDATE SET
    url=CASE WHEN coalesce(gigs.detail_observed_at,'') > excluded.detail_observed_at
        THEN gigs.url ELSE excluded.url END,
    seller_username=coalesce(excluded.seller_username, gigs.seller_username),
    seller_id=coalesce(excluded.seller_id, gigs.seller_id),
    title=CASE WHEN coalesce(gigs.detail_observed_at,'') > excluded.detail_observed_at
        THEN gigs.title ELSE excluded.title END,
    category_id=coalesce(excluded.category_id, gigs.category_id),
    sub_category_id=coalesce(excluded.sub_category_id, gigs.sub_category_id),
    nested_sub_category_id=coalesce(excluded.nested_sub_category_id, gigs.nested_sub_category_id),
    data_json=CASE WHEN coalesce(gigs.detail_observed_at,'') > excluded.detail_observed_at
        THEN gigs.data_json ELSE excluded.data_json END,
    content_hash=CASE WHEN coalesce(gigs.detail_observed_at,'') > excluded.detail_observed_at
        THEN gigs.content_hash ELSE excluded.content_hash END,
    detail_observed_at=max(coalesce(gigs.detail_observed_at,''), excluded.detail_observed_at),
    first_seen_at=min(gigs.first_seen_at, excluded.first_seen_at),
    last_seen_at=max(gigs.last_seen_at, excluded.last_seen_at)
"""


LEVELS = ("categoryId", "subCategoryId", "nestedSubCategoryId")


def matches(url):
    try:
        gig_url(url)
    except ParseError:
        return False
    return True


def parse(body, url):
    try:
        data, soup, canonical = _decode(body)
        if canonical and urlsplit(page_url(canonical)).path.startswith("/categories/"):
            # Fiverr serves a removed or paused gig as its category page (HTTP 200).
            raise ParseError(GIG_UNAVAILABLE)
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


def save(db, data, observed_at):
    gig_id = data["gig_id"]
    seller = data["seller"]
    username = seller.get("username")
    seller_id = int(seller["id"]) if seller.get("id") is not None else None
    if username:
        seller_name(db, username, seller_id, observed_at)
        if seller.get("source"):
            seller_data(db, username, seller_id, {"gig_page": seller["source"]}, observed_at)
    ids = {level: None for level in LEVELS}
    for item in data["categories"]:
        parent = int(item["parent_id"]) if item["parent_id"] is not None else None
        category(db, item["id"], parent, item["role"], item["name"], observed_at)
        ids[item["role"]] = int(item["id"])
    gig = {key: data[key] for key in ("title", "description", "packages", "portfolio")}
    gig["seller"] = {"id": seller.get("id"), "username": username}
    gig["categories"] = data["categories"]
    gig["review_ids"] = [review["id"] for review in data["reviews"]]
    gig["all_reviews"] = False
    db.execute(
        UPSERT_GIG,
        (
            gig_id,
            data["url"],
            username,
            seller_id,
            data["title"],
            *(ids[level] for level in LEVELS),
            encode(gig),
            content_hash(gig),
            observed_at,
            observed_at,
            observed_at,
        ),
    )
    changed = snapshot(db, "gig", gig_id, gig, observed_at)
    reviews = 0
    for review in data["reviews"]:
        reviews += save_review(db, review, gig_id, observed_at)
    media = media_urls(db, "gig", gig_id, data["media_references"], observed_at)
    return {"gig_snapshot": int(changed), "reviews": reviews, "media": media}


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
