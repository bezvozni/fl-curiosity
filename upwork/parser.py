"""Canonical Upwork entry point (ADR-0002): parse(body, url, kind) -> Page.

Each page kind parses in its own module in kinds/ (job, search, category, directory); text
fields shared by cards and job pages are in fields.py, server state in nuxt.py and URL rules
in urls.py. parse() here only picks the kind and wraps its result in the shared Page.
"""

from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..model import Page, Request
from .fields import (
    DOM_VERSION,
    FIELD_VERSION,
    MONEY,
    client_fields,
    match,
    money_display,
    num,
    parse_dom_card,
    parse_dom_detail,
    price_mentions,
    section_between,
    terms,
)
from .kinds import category, directory, job, search
from .kinds.job import JOB_PRIVATE, JOB_UNAVAILABLE, private_listing
from .urls import BASE, DOMAINS, category_link, job_id, job_link, start_url

NAME = "upwork"
# A closed or private job is the site's final answer: the queue never retries it.
GONE_ERRORS = frozenset({JOB_UNAVAILABLE, JOB_PRIVATE})


def parse(body: bytes, url: str, kind="listing"):
    soup = BeautifulSoup(body.decode("utf-8-sig"), "html.parser")
    if kind == "detail":
        return Page(records=[job.read(soup, url)], followups=[])
    if directory.matches(url):
        return Page(records=[], followups=[Request(url=u) for u in directory.read(soup, url)])
    if category.matches(url):
        jobs = category.read(soup, url)
        followups = [
            Request(
                url=r.data["source"].get("native_url")
                or urljoin(url, r.data["source"].get("url", r.url)),
                kind="detail",
            )
            for r in jobs
        ]
        return Page(records=jobs, followups=followups)
    jobs, next_url = search.read(soup, url)
    followups = [Request(url=r.url, kind="detail") for r in jobs]
    if next_url:
        followups.append(Request(url=next_url))
    return Page(records=jobs, followups=followups)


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
