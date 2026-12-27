"""Upwork URL patterns in one place: build, validate and read ids/paths from URLs.

Pure functions: no network, no page parsing, no database.
"""

import re
from urllib.parse import urlencode, urljoin, urlsplit

from collector.model import ParseError

BASE = "https://www.upwork.com"
DOMAINS = ("www.upwork.com", "upwork.com")


def start_url(query=""):
    """The newest jobs search, or a search for query; newest first, page 1."""
    if not query:
        return BASE + "/nx/search/jobs/?" + urlencode({"sort": "recency", "page": 1})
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


def section_link(value):
    """Whether this is a page of open jobs by topic (/freelance-jobs/, /freelance-jobs/graphic-design/).

    Upwork sends the address of a removed job there with HTTP 200 (18 jobs on 27.12.2026,
    issue #39)."""
    parsed = urlsplit(urljoin(BASE, value))
    return parsed.hostname in DOMAINS and bool(
        re.fullmatch(r"/freelance-jobs(?:/(?!apply(?:/|$))[a-z0-9-]+)*/?", parsed.path)
    )
