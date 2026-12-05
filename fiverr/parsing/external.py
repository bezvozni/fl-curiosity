"""Gig URLs the caller already has (a search engine, a list, an old run); no network."""

from ...model import ParseError
from ..urls import gig_url
from .discovery import DiscoveryResult, Gig, native_id, unique_gigs


def parse_external(items, *, source="provided-results"):
    """items: gig URLs, or dicts with url and optional id and title."""
    if not isinstance(items, (list, tuple)) or not isinstance(source, str) or not source.strip():
        raise ParseError("discovery_invalid_external_input")
    gigs = []
    for index, row in enumerate(items):
        if isinstance(row, str):
            row = {"url": row}
        if not isinstance(row, dict):
            raise ParseError("discovery_invalid_external_item")
        target = gig_url(row.get("url"))
        identity = native_id(row["id"]) if row.get("id") is not None else None
        title = row.get("title")
        if title is not None and not isinstance(title, str):
            raise ParseError("discovery_invalid_external_title")
        gigs.append(Gig(target, identity, title, f"items[{index}]"))
    return DiscoveryResult(
        "external",
        source,
        unique_gigs(gigs),
        pagination="not_applicable",
        limitations=(
            "Supplied results only; engine querying, freshness and coverage belong to the caller.",
        ),
    )
