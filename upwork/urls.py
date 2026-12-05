"""Upwork URL patterns in one place: build, validate and read ids/paths from URLs.

Pure functions: no network, no page parsing, no database.
"""

import re
from urllib.parse import urlencode, urljoin, urlsplit

from ..model import ParseError

BASE = "https://www.upwork.com"
DOMAINS = ("www.upwork.com", "upwork.com")


def start_url(query=""):
    if not query:
        return BASE + "/freelance-jobs/"
    if query.startswith("category:"):
        slug = query.removeprefix("category:")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
            raise ParseError("invalid_upwork_category_slug")
        return BASE + "/freelance-jobs/" + slug + "/"
    return BASE + "/nx/search/jobs/?" + urlencode({"sort": "recency", "q": query, "page": 1})


def job_id(value, *, strict=True):
    if not isinstance(value, str):
        raise ValueError("Job ID must be a string")
    m = re.search(r"~(0\d+)" if strict else r"~(\d+)", value)
    if not m:
        raise ValueError("Missing stable job ID")
    return "~" + m[1]


def job_link(value):
    parsed = urlsplit(urljoin(BASE, value))
    match = re.fullmatch(r"/(?:jobs|freelance-jobs/apply)/(?:[^/]*_)?(~\d+)/?", parsed.path)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in DOMAINS
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or not match
    ):
        raise ParseError("invalid_upwork_job_url")
    return match[1], BASE + "/jobs/" + match[1]


def category_link(value):
    parts = urlsplit(urljoin(BASE, value))
    if (
        parts.scheme != "https"
        or parts.hostname not in DOMAINS
        or parts.username
        or parts.password
        or parts.port not in (None, 443)
        or parts.query
        or parts.fragment
        or not re.fullmatch(r"/freelance-jobs/[a-z0-9]+(?:-[a-z0-9]+)*/?", parts.path)
        or parts.path.rstrip("/") == "/freelance-jobs/apply"
    ):
        raise ParseError("invalid_upwork_category_url")
    return BASE + parts.path.rstrip("/") + "/"
