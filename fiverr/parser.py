"""Canonical Fiverr entry point (ADR-0002): parse(body, url, kind) -> Page.

The parsing itself lives in parsing/page.py, URL rules in urls.py and the gig table
columns in db/tables.py. This module names the public interface and the parsing
functions that collectors call by parser.<name>.
"""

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
    parse,
    parse_category,
    parse_page,
    parse_page_research,
    public_page_metadata,
    required,
)
from .urls import BASE, DOMAINS, canonical_fiverr_url, category_path, start_url

NAME = "fiverr"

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
