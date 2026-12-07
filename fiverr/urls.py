"""Every Fiverr URL pattern in one place: build URLs, validate them, read ids and paths from them.

Pure functions: no network, no parsing of page bodies, no database.
"""

import re
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

from ..model import ParseError

BASE = "https://www.fiverr.com"
DOMAINS = ("www.fiverr.com", "fiverr.com")

# First path segments that belong to Fiverr itself, never to a seller.
RESERVED = {
    "api",
    "categories",
    "gigs",
    "search",
    "search_results",
    "users",
    "user_sessions",
    "orders",
    "inbox",
    "login",
    "join",
    "pro",
    "pages",
    "support",
    "resources",
    "s",
}

CATEGORY_PATH = r"/categories/[A-Za-z0-9-]+(?:/[A-Za-z0-9-]+)*"
SITEMAP_PATH = r"/sitemap_(gigs|users|tags)(?:[1-9]\d*)?\.xml(?:\.gz)?"


def _on_fiverr(parts):
    return (
        parts.scheme == "https"
        and parts.hostname in DOMAINS
        and not parts.username
        and not parts.password
        and parts.port in (None, 443)
    )


# Collector URLs: listings, gig pages and categories


def start_url(query=""):
    """The first listing page: a search query, or "category:<path>" for a category."""
    if query.startswith("category:"):
        path = query.removeprefix("category:").strip("/")
        if not re.fullmatch(r"[a-zA-Z0-9-]+(?:/[a-zA-Z0-9-]+)*", path):
            raise ParseError("invalid_fiverr_category_path")
        return BASE + "/categories/" + path + "?page=1"
    return BASE + "/search/gigs?" + urlencode({"query": query or "video editing", "page": 1})


def page_url(value):
    """A Fiverr page address without query and fragment; anything off Fiverr is an error."""
    parts = urlsplit(urljoin(BASE, value))
    if not _on_fiverr(parts):
        raise ParseError("invalid_fiverr_url")
    return urlunsplit(("https", "www.fiverr.com", parts.path.rstrip("/"), "", ""))


def canonical_fiverr_url(value, segments=2):
    """BASE + path when the value is a Fiverr URL with exactly `segments` path parts, else None.

    Two segments are a gig (/seller/gig), one is a seller profile (/seller).
    """
    if not isinstance(value, str):
        return None
    try:
        page_url(value)
        parts = urlsplit(urljoin(BASE, value))
        if len(parts.path.strip("/").split("/")) != segments:
            return None
        result = BASE + parts.path
    except (ValueError, TypeError):
        return None
    return result


def category_path(value):
    """The /categories/... path of a category URL or path without query; ValueError otherwise."""
    if not isinstance(value, str) or not value:
        raise ValueError("invalid_category_path")
    try:
        parts = urlsplit(value)
        if parts.scheme or parts.netloc:
            if not _on_fiverr(parts):
                raise ValueError("invalid_category_path")
        if parts.query or parts.fragment or not re.fullmatch(CATEGORY_PATH + "/*", parts.path):
            raise ValueError("invalid_category_path")
    except ValueError:
        raise ValueError("invalid_category_path") from None
    return parts.path.rstrip("/")


# Discovery URLs: stricter checks before a discovery call fetches a page or returns a follow-up


def public_url(value):
    """A public Fiverr URL with its query kept; rejects traversal, encoded slashes and fragments."""
    if not isinstance(value, str) or not value or len(value) > 8192:
        raise ParseError("discovery_invalid_url")
    if "\\" in value or any(ord(char) < 32 for char in value):
        raise ParseError("discovery_invalid_url")
    try:
        parts = urlsplit(urljoin(BASE, value))
        valid = (
            _on_fiverr(parts)
            and not parts.fragment
            and all(unquote(piece) not in (".", "..") for piece in parts.path.split("/"))
            and not re.search(r"%2f|%5c", parts.path, re.I)
        )
    except ValueError:
        valid = False
    if not valid:
        raise ParseError("discovery_invalid_url")
    return urlunsplit(("https", "www.fiverr.com", parts.path.rstrip("/"), parts.query, ""))


def gig_url(value):
    """https://www.fiverr.com/<seller>/<gig> without query."""
    parts = urlsplit(public_url(value))
    pieces = parts.path.strip("/").split("/")
    if (
        len(pieces) != 2
        or pieces[0].lower() in RESERVED
        or not re.fullmatch(r"[A-Za-z0-9_]+", pieces[0])
        or not re.fullmatch(r"[A-Za-z0-9_-]+", pieces[1])
    ):
        raise ParseError("discovery_expected_gig_url")
    return urlunsplit(parts._replace(query=""))


def seller_url(value):
    """https://www.fiverr.com/<seller>, a public seller profile."""
    address = public_url(value)
    pieces = urlsplit(address).path.strip("/").split("/")
    if (
        len(pieces) != 1
        or pieces[0].lower() in RESERVED
        or not re.fullmatch(r"[A-Za-z0-9_]+", pieces[0])
    ):
        raise ParseError("discovery_expected_seller_url")
    return address


# All reviews of a seller, every gig, newest first, page after page. The route and its cursor
# (last_star_rating_id, last_review_id, last_score) are the ones the public seller page uses.
REVIEWS_PATH = "/seller_page/api/reviews"
# The reviews API reads "limit" (page_size is ignored: 5 reviews a page); 50 is its most, a
# larger limit answers {} with HTTP 200 (probe through the gateway, 07.12.2026, issue #148).
REVIEWS_PAGE_SIZE = 50


def seller_reviews_url(user_id, after=None):
    """after: the last review of the previous page ({"id", "score", "star_rating_id"})."""
    if type(user_id) is not int or user_id < 1:
        raise ParseError("fiverr_invalid_review_user")
    query = [("user_id", user_id), ("as_seller", "true"), ("sort_by", "recent")]
    if after is not None:
        query += [
            ("last_star_rating_id", after.get("star_rating_id") or after["id"]),
            ("last_review_id", after["id"]),
            ("last_score", after.get("score") if after.get("score") is not None else 0),
        ]
    query.append(("limit", REVIEWS_PAGE_SIZE))
    return BASE + REVIEWS_PATH + "?" + urlencode(query)


def reviews_user(url):
    """The seller id of a reviews API URL, or ParseError for any other URL."""
    parts = urlsplit(url)
    if not _on_fiverr(parts) or parts.path.rstrip("/") != REVIEWS_PATH:
        raise ParseError("fiverr_expected_reviews_url")
    values = dict(parse_qsl(parts.query))
    user = values.get("user_id", "")
    if not user.isascii() or not user.isdigit() or int(user) < 1:
        raise ParseError("fiverr_invalid_review_user")
    return int(user)


def seller_of_gig(value):
    """The seller profile URL of a gig URL."""
    return seller_url(BASE + "/" + urlsplit(gig_url(value)).path.strip("/").split("/", 1)[0])


def category_listing_url(value):
    """A category listing with its filters and page, at least two levels deep."""
    address = public_url(value)
    if not re.fullmatch(r"/categories/[A-Za-z0-9-]+(?:/[A-Za-z0-9-]+)+", urlsplit(address).path):
        raise ParseError("discovery_expected_category_listing")
    return address


def search_url(value):
    """A search (/search/gigs) or tag (/gigs/<tag>) listing with its query."""
    address = public_url(value)
    if not re.fullmatch(r"/search(?:/gigs)?|/gigs/[^\s/?#]+", urlsplit(address).path):
        raise ParseError("discovery_expected_search_or_tag_url")
    return address


def sitemap_url(value):
    """(address, family) of an official sitemap; family is gigs, users or tags."""
    address = public_url(value)
    parts = urlsplit(address)
    match = re.fullmatch(SITEMAP_PATH, parts.path)
    if not match or parts.query:
        raise ParseError("discovery_expected_sitemap_url")
    return address, match[1]


# The body the site adapter (fetch.py) gives for the index's 404: the seller has no portfolio
# (seen 07.12.2026 for sellers without one); saved as seller_portfolio.has_portfolio = 0.
NO_PORTFOLIO = b'{"fl_curiosity_no_portfolio": true}'


def portfolio_index(url):
    """True for a seller's portfolio index route (not one project of it)."""
    parts = urlsplit(url)
    return parts.hostname in DOMAINS and bool(
        re.fullmatch(r"/portfolio/api/sellers/[^/]+/portfolio/?", parts.path)
    )


def category_page(value):
    """A category's own page without filters (/categories/<vertical>/<category>[/<nested>]),
    or None: a landing page (/categories/<vertical>), a query or another path."""
    parts = urlsplit(value)
    if not _on_fiverr(parts) or parts.query or parts.fragment:
        return None
    path = parts.path.rstrip("/")
    if not re.fullmatch(r"/categories(?:/[A-Za-z0-9-]+){2,}", path):
        return None
    return BASE + path
