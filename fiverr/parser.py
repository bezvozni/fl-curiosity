"""Canonical Fiverr entry point (ADR-0002): parse(body, url, kind) -> Page.

The parsing itself lives in parsing/page.py and kinds/, URL rules in urls.py and the gig
table columns in db/tables.py. This module names the public interface and the parsing
functions that collectors call by parser.<name>.
"""

from ..model import Page, ParseError, Record, Request

from .db.tables import TABLE_COLUMNS
from .parsing.page import (
    GIG_PARSER_VERSION,
    MINIMAL_FIELDS,
    SEARCH_PARSER_VERSION,
    PageError,
    _decode,
    _listing_model,
    card_displays,
    card_fields,
    detail_fields,
    extract_json,
    listing_fields,
    media_references,
    parse as parse_page_body,
    parse_category,
    parse_page,
    parse_page_research,
    public_page_metadata,
    required,
)
from .kinds import kind_of
from .urls import BASE, DOMAINS, canonical_fiverr_url, category_path, seller_of_gig, start_url

NAME = "fiverr"

# Entities whose detail pages are parsed and followed only by their kinds/ module.
KIND_PAGES = ("seller", "reviews")


def _request(url):
    item = kind_of(url)
    return Request(url, item.task if item is not None else "detail")


def _records(item, data):
    if item.kind == "seller":
        return [
            Record(
                str(data["seller_id"]),
                "seller",
                data["username"],
                data["url"],
                data={"seller": data["seller"], "gigs": data["gigs"]},
            )
        ]
    return [
        Record(
            review["id"],
            "review",
            review["author"] or "",
            data["url"],
            review["comment"] or "",
            data={"gig_id": review["gig_id"], "source": review["source"]},
        )
        for review in data["reviews"]
        if review["id"]
    ]


def parse(body, url, kind="listing"):
    """One page and the pages it leads to: a gig page also leads to its seller's profile,
    the profile to the seller's gigs and all their reviews."""
    if kind == "detail":
        item = kind_of(url, "detail")
        if item is not None and item.kind in KIND_PAGES:
            data = item.parse(body, url)
            return Page(
                _records(item, data),
                [_request(target) for target in item.leads_to(data)],
            )
    page = parse_page_body(body, url, kind)
    if kind == "detail" and any(record.kind == "gig" for record in page.records):
        try:
            page.followups.append(Request(seller_of_gig(url), "detail"))
        except ParseError:
            pass
    return page


__all__ = (
    "NAME",
    "DOMAINS",
    "BASE",
    "start_url",
    "parse",
    "TABLE_COLUMNS",
    "GIG_PARSER_VERSION",
    "MINIMAL_FIELDS",
    "SEARCH_PARSER_VERSION",
    "PageError",
    "card_displays",
    "card_fields",
    "detail_fields",
    "extract_json",
    "listing_fields",
    "media_references",
    "parse_category",
    "parse_page",
    "parse_page_research",
    "public_page_metadata",
    "required",
    "canonical_fiverr_url",
    "category_path",
)
