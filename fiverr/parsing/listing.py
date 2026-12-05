"""Gigs and the next page from one category, search or tag listing.

Reuses the canonical listing parser (parsing/page.py) instead of a second implementation.
"""

import json

from ..urls import category_listing_url, gig_url, search_url
from .discovery import DiscoveryResult, Followup, Gig, unique_gigs
from .page import parse as parse_page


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
