"""Canonical Upwork entry point (ADR-0002): parse(body, url, kind) -> Page.

The parsing itself lives in parsing/page.py and URL rules in urls.py. This module names the
public interface and the parsing functions that collectors call by parser.<name>.
"""

from .parsing.page import (
    DOM_VERSION,
    FIELD_VERSION,
    JOB_PRIVATE,
    JOB_UNAVAILABLE,
    MONEY,
    client_fields,
    match,
    money_display,
    num,
    parse,
    parse_dom_card,
    parse_dom_detail,
    price_mentions,
    private_listing,
    section_between,
    terms,
)
from .urls import BASE, DOMAINS, category_link, job_id, job_link, start_url

NAME = "upwork"
# A closed or private job is the site's final answer: the queue never retries it.
GONE_ERRORS = frozenset({JOB_UNAVAILABLE, JOB_PRIVATE})

__all__ = (
    "NAME",
    "GONE_ERRORS",
    "DOMAINS",
    "BASE",
    "start_url",
    "parse",
    "job_id",
    "job_link",
    "category_link",
    "MONEY",
    "DOM_VERSION",
    "FIELD_VERSION",
    "JOB_UNAVAILABLE",
    "JOB_PRIVATE",
    "num",
    "match",
    "money_display",
    "terms",
    "client_fields",
    "section_between",
    "price_mentions",
    "parse_dom_detail",
    "parse_dom_card",
    "private_listing",
)
