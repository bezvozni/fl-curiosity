"""Canonical Fiverr parsing for Page, relational rows and file-stage projections.

Keep source pointers and partial coverage. A reference is never a downloaded file.
Optional zero, false, null and empty values retain their original meaning.

The v6 row projection was reconstructed from the retained schema, stored
observations and regression contracts. Complete native objects remain in raw_json.
"""

import argparse
import sys as _sys
from collections import defaultdict, deque
from copy import deepcopy
import json
import re
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit
from bs4 import BeautifulSoup
from ..model import BlockedError, Page, ParseError, Record, Request
from .contracts import (
    VERSION,
    RAW,
    PARSED,
    identity,
    require,
    read_json,
    artifact_path,
    run_lock,
    write_json,
    file_cli_error,
)
from .portfolio import parse_api, portfolio_media, portfolio_requests, portfolio_summary

NAME = "fiverr"
DOMAINS = ("www.fiverr.com", "fiverr.com")
BASE = "https://www.fiverr.com"
GIG_PARSER_VERSION = 3
SEARCH_PARSER_VERSION = 3
MINIMAL_FIELDS = ("page", "position_on_page", "gig_id", "details_url", "title", "seller_name")

TABLE_COLUMNS = {
    "users": ("row_id", "observation_id", "platform_user_id", "username", "raw_json"),
    "sellers": ("row_id", "observation_id", "seller_id", "user_row_id", "raw_json"),
    "gigs": (
        "row_id",
        "observation_id",
        "gig_id",
        "seller_row_id",
        "details_url",
        "title",
        "packages_json",
        "raw_json",
    ),
    "categories": ("row_id", "observation_id", "category_id", "parent_row_id", "name", "raw_json"),
    "gig_categories": ("row_id", "observation_id", "gig_row_id", "category_row_id", "role"),
    "reviews": (
        "row_id",
        "observation_id",
        "review_id",
        "gig_row_id",
        "author_row_id",
        "rating",
        "created_at",
        "raw_json",
    ),
    "media": ("row_id", "observation_id", "gig_row_id", "position", "scope", "kind", "raw_json"),
    "media_links": (
        "row_id",
        "observation_id",
        "media_row_id",
        "url",
        "source_path",
        "requires_resolution",
    ),
}

_MISSING = object()


# Shared decoding, identities and normalized models


class PageError(ParseError):
    """A Fiverr response failed its declared page contract."""


def required(obj, key, path, predicate):
    if key not in obj:
        raise PageError("missing_field:" + path + "." + key)
    value = obj[key]
    if not predicate(value):
        raise PageError("invalid_field:" + path + "." + key)
    return value


def _object(value, field):
    if not isinstance(value, dict):
        raise ValueError("invalid_" + field)
    return value


def _optional_object(value, field):
    return {} if value is None else _object(value, field)


def _identifier(value, field):
    if type(value) not in (str, int) or not str(value).isdigit() or int(value) <= 0:
        raise ValueError("missing_or_invalid_" + field)
    return str(value)


def _encode(value):
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _url(value):
    parts = urlsplit(urljoin(BASE, value))
    if (
        parts.scheme != "https"
        or parts.hostname not in DOMAINS
        or parts.username
        or parts.password
        or parts.port not in (None, 443)
    ):
        raise ParseError("invalid_fiverr_url")
    return urlunsplit(("https", "www.fiverr.com", parts.path.rstrip("/"), "", ""))


def canonical_fiverr_url(value, segments=2):
    if not isinstance(value, str):
        return None
    try:
        _url(value)
        parts = urlsplit(urljoin(BASE, value))
        if len(parts.path.strip("/").split("/")) != segments:
            return None
        result = BASE + parts.path
    except (ValueError, TypeError):
        return None
    return result


def category_path(value):
    if not isinstance(value, str) or not value:
        raise ValueError("invalid_category_path")
    try:
        parts = urlsplit(value)
        if parts.scheme or parts.netloc:
            if (
                parts.scheme != "https"
                or parts.hostname not in ("www.fiverr.com", "fiverr.com")
                or parts.username
                or parts.password
                or parts.port not in (None, 443)
            ):
                raise ValueError("invalid_category_path")
        if (
            parts.query
            or parts.fragment
            or not re.fullmatch(r"/categories/[A-Za-z0-9-]+(?:/[A-Za-z0-9-]+)*/*", parts.path)
        ):
            raise ValueError("invalid_category_path")
    except ValueError:
        raise ValueError("invalid_category_path") from None
    return parts.path.rstrip("/")


def _decode(body, role=None, allow_directory=False):
    text = body.decode("utf-8-sig") if isinstance(body, bytes) else body
    soup, canonical = None, None

    def fail(code):
        if role == "gig":
            raise ValueError("missing_gig_json" if code == "missing" else "invalid_gig_json")
        if role:
            raise PageError(
                ("missing_" + role + "_payload")
                if code == "missing"
                else "invalid_" + role + "_" + code
            )
        raise ParseError(
            {
                "missing": "fiverr_server_json_missing",
                "json": "fiverr_json_invalid",
                "schema": "fiverr_schema_invalid",
            }[code]
        )

    if text.lstrip().startswith("{"):
        encoded = text
    else:
        soup = BeautifulSoup(text, "html.parser")
        title = soup.title.get_text(" ", strip=True).lower() if soup.title else ""
        script = soup.find("script", id="perseus-initial-props")
        challenge = soup.select_one(
            "#px-captcha, #captcha-container, #challenge-running, #challenge-form"
        ) or title.startswith(("access denied", "just a moment", "verify you are human"))
        if script is None and any(
            v in soup.get_text(" ", strip=True).lower()
            for v in ("press & hold", "complete the task", "it needs a human touch")
        ):
            challenge = True
        if challenge:
            if role in ("search", "category"):
                raise PageError("challenge")
            raise BlockedError("fiverr_browser_challenge")
        link = soup.select_one('link[rel="canonical"]')
        canonical = link.get("href") if link else None
        if script is None:
            if allow_directory:
                return {}, soup, canonical
            fail("missing")
        encoded = script.get_text()
    try:
        data = json.loads(encoded)
    except ValueError:
        fail("json")
    if not isinstance(data, dict):
        fail("schema")
    return data, soup, canonical


def _references(value, path="", strict=False):
    """One traversal for scalar/list/dict references, including PDF page arrays."""
    # Fiverr uses empty strings for unavailable variants in otherwise valid slides.
    if value is None or value == "":
        return []
    result = []
    if isinstance(value, dict):
        for key, child in value.items():
            result.extend(_references(child, path + "." + key if path else key, strict))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            result.extend(_references(child, f"{path}[{index}]", strict))
    elif isinstance(value, str):
        try:
            parts = urlsplit(value)
            valid = (
                parts.scheme in ("https", "http")
                and parts.hostname
                and not parts.username
                and not parts.password
            )
            parts.port
        except ValueError:
            valid = False
        if valid:
            result.append(
                {"url": value, "source_path": path, "requires_resolution": "PLACEHOLDER" in value}
            )
        elif strict:
            raise ValueError("invalid_media_url")
    elif strict:
        raise ValueError("invalid_media_reference")
    return result


def _detail_model(
    payload, url=None, full=False, rating_keys=("value", "score", "rating"), include_portfolio=True
):
    general = _object(_object(payload, "payload").get("general"), "general")
    gid = _identifier(general.get("gigId"), "gigId")
    title = general.get("gigTitle")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("missing_gigTitle")
    sid = (
        _identifier(general.get("sellerId"), "sellerId")
        if full or general.get("sellerId") is not None
        else None
    )
    seller = _optional_object(payload.get("seller"), "seller")
    user = _optional_object(seller.get("user"), "seller_user")
    if user.get("id") is not None and sid is not None and str(user["id"]) != sid:
        raise ValueError("seller_identity_mismatch")
    username = user.get("name")
    if username is not None and not isinstance(username, str):
        raise ValueError("invalid_username")
    if url is not None or full:
        address = canonical_fiverr_url(url)
        if not address:
            raise ValueError("invalid_gig_url")
        parts = urlsplit(url)
        if full and (
            parts.scheme != "https"
            or parts.hostname not in DOMAINS
            or parts.query
            or parts.fragment
        ):
            raise ValueError("invalid_gig_url")
        expected = urlsplit(address).path.strip("/").split("/")[0]
        overview = _optional_object(payload.get("overview"), "overview")
        observed = username or _optional_object(overview.get("seller"), "overview_seller").get(
            "username"
        )
        if observed is not None and observed != expected:
            raise ValueError("seller_mismatch")
    categories = []
    parent = None
    for key, label in (
        ("categoryId", "categoryName"),
        ("subCategoryId", "subCategoryName"),
        ("nestedSubCategoryId", "nestedSubCategoryName"),
    ):
        value = general.get(key)
        if value is None:
            continue
        cid = _identifier(value, key)
        name = general.get(label)
        if name is not None and not isinstance(name, str):
            raise ValueError("invalid_" + label)
        categories.append({"id": cid, "name": name, "parent_id": parent, "role": key})
        parent = cid
    block = _optional_object(payload.get("reviews"), "reviews")
    if block.get("gig_id") is not None and str(block["gig_id"]) != gid:
        raise ValueError("review_gig_mismatch")
    reviews = block.get("reviews", [])
    if not isinstance(reviews, list):
        raise ValueError("invalid_reviews")
    normalized = []
    for review in reviews:
        _object(review, "review")
        if review.get("gig_id") is not None and str(review["gig_id"]) != gid:
            raise ValueError("review_gig_mismatch")
        rating = next((review[k] for k in rating_keys if review.get(k) is not None), None)
        if rating is not None and (type(rating) not in (int, float) or not 0 <= rating <= 5):
            raise ValueError("invalid_review_rating")
        at = review.get("created_at")
        if at is not None and type(at) not in (str, int, float):
            raise ValueError("invalid_review_created_at")
        normalized.append(
            {
                "id": str(review["id"]) if review.get("id") is not None else None,
                "author": review.get("username"),
                "rating": float(rating) if rating is not None else None,
                "comment": review.get("comment"),
                "created_at": at,
                "source": review,
            }
        )
    gallery = _optional_object(payload.get("gallery"), "gallery")
    slides = gallery.get("slides", [])
    if not isinstance(slides, list):
        raise ValueError("invalid_gallery_slides")
    media = []
    references = []
    for index, wrapper in enumerate(slides):
        slide = _object(_object(wrapper, "gallery_wrapper").get("slide"), "gallery_slide")
        flag = slide.get("isWorkSample")
        kind = slide.get("itemScopeType")
        if flag is not None and type(flag) is not bool:
            raise ValueError("invalid_isWorkSample")
        if kind is not None and not isinstance(kind, str):
            raise ValueError("invalid_media_kind")
        scope = "delivered_work" if flag else "gig_gallery"
        refs = []
        for key, child in slide.items():
            if (
                full
                and key in ("src", "thumbnail", "videoSrc", "stream_url")
                and child is not None
                and not isinstance(child, str)
            ):
                raise ValueError("invalid_media_url")
            if full and key == "media" and child is not None:
                _object(child, "media_variants")
            refs.extend(
                _references(
                    child,
                    key,
                    full and key in ("src", "thumbnail", "videoSrc", "stream_url", "media"),
                )
            )
        media.append(
            {
                "position": index + 1,
                "scope": scope,
                "kind": kind,
                "source": slide,
                "references": refs,
            }
        )
        references.extend(
            {
                **r,
                "source_path": f"gallery.slides[{index}].slide." + r["source_path"],
                "scope": scope,
                "downloaded": False,
            }
            for r in refs
        )
    if include_portfolio:
        for item in portfolio_media(payload, _references):
            media.append(item)
            references.extend(
                {**ref, "scope": item["scope"], "downloaded": False} for ref in item["references"]
            )
    projection = {
        "seller": {"id": sid, "username": username, "source": seller},
        "categories": categories,
        "packages": payload.get("packages"),
        "reviews": normalized,
        "reviews_complete": False,
        "media_references": references,
        "original_media_complete": False,
        "source_format": "perseus-initial-props",
    }
    if include_portfolio:
        projection["portfolio"] = portfolio_summary(payload)
    return {
        "id": gid,
        "title": title,
        "seller_id": sid,
        "username": username,
        "reviews": normalized,
        "media": media,
        "projection": projection,
    }


def extract_json(html, url, expected_gig_id=None):
    data, soup, canonical = _decode(html, "gig")
    if not (data.get("general") or {}).get("gigId"):
        from .gig_availability import unavailable_evidence

        if unavailable_evidence(html):
            raise ValueError("gig_unavailable")
    model = _detail_model(data, url, full=True)
    # Acquisition identity is confirmed by native ID or the actual canonical URL.
    if expected_gig_id is not None:
        if model["id"] != str(expected_gig_id):
            raise ValueError("gig_id_mismatch")
    elif canonical is None or canonical_fiverr_url(canonical) != url:
        raise ValueError("canonical_identity_not_confirmed")
    return data


def _card_entry(gig, page, position, source_path, require_seller=False):
    text = lambda v: isinstance(v, str) and bool(v.strip())
    if not isinstance(gig, dict):
        raise PageError("invalid_field:" + source_path)
    gid = gig.get("gig_id", gig.get("gigId"))
    if type(gid) not in (str, int) or not str(gid).isdigit() or int(gid) < 1:
        raise PageError("invalid_field:" + source_path + ".gig_id")
    title = required(gig, "title", source_path, text)
    seller = (
        required(gig, "seller_name", source_path, text)
        if require_seller
        else gig.get("seller_name")
    )
    address = canonical_fiverr_url(required(gig, "gig_url", source_path, text))
    if not address:
        raise PageError("invalid_field:" + source_path + ".gig_url")
    return {
        "page": page,
        "position_on_page": position,
        "gig_id": gid,
        "details_url": address,
        "title": title,
        "seller_name": seller,
        "field_profile": "minimal-v1",
        "source": gig,
        "source_path": source_path,
    }


def _listing_model(data, page, query=_MISSING, strict=False):
    if type(page) is not int or page < 1:
        raise PageError("invalid_page")
    text = lambda v: isinstance(v, str) and bool(v.strip())
    if query is not _MISSING:
        observed = (
            required(data, "listingQuery", "root", text) if strict else data.get("listingQuery")
        )
        if observed is not None and observed != query:
            raise PageError("query_mismatch")
    attrs = data.get("listingAttributes") or {}
    pagination = (data.get("appData") or {}).get("pagination") or {}
    if not isinstance(attrs, dict) or not isinstance(pagination, dict):
        raise PageError("invalid_listing_identity")
    observed = attrs.get("page", pagination.get("page"))
    if observed is None:
        observed = required(attrs, "page", "listingAttributes", lambda v: type(v) is int and v > 0)
    if type(observed) is not int or observed != page:
        raise PageError("page_mismatch")
    raw = data.get("rawListingData") or {}
    if not isinstance(raw, dict):
        raise PageError("invalid_listing_schema")
    if "has_more" in raw:
        more = required(raw, "has_more", "rawListingData", lambda v: type(v) is bool)
    elif "total" not in pagination or "page_size" not in pagination:
        more = required(raw, "has_more", "rawListingData", lambda v: type(v) is bool)
    else:
        total = required(pagination, "total", "pagination", lambda v: type(v) is int and v >= 0)
        size = required(pagination, "page_size", "pagination", lambda v: type(v) is int and v > 0)
        more = page * size < total
    listings = data.get("listings")
    if listings is None and "items" in data:
        listings = [{"gigs": required(data, "items", "root", lambda v: isinstance(v, list))}]
    if not isinstance(listings, list):
        raise PageError("missing_field:root.listings")
    entries = []
    for li, listing in enumerate(listings):
        path = f"listings[{li}]"
        if not isinstance(listing, dict):
            raise PageError("invalid_field:" + path)
        for gi, gig in enumerate(required(listing, "gigs", path, lambda v: isinstance(v, list))):
            entries.append(_card_entry(gig, page, len(entries) + 1, path + f".gigs[{gi}]", strict))
    if not entries and more:
        raise PageError("empty_but_has_more")
    return {
        "entries": entries,
        "has_more": more,
        "attrs": attrs,
        "raw": raw,
        "listings": listings,
        "pagination": pagination,
    }


# Output projections retain their published field shapes


def detail_fields(payload):
    return _detail_model(payload)["projection"]


def card_fields(gig, position):
    refs = []
    for key in ("assets", "attachments", "filtered_delivery_attachments"):
        refs.extend(
            {**r, "scope": "listing_card", "downloaded": False}
            for r in _references(gig.get(key), "card." + key)
        )
    return {
        "seller": {
            key: gig.get(key)
            for key in (
                "seller_id",
                "seller_name",
                "seller_level",
                "seller_country",
                "seller_rating",
                "seller_online",
                "is_pro",
            )
        },
        "price": gig.get("price_i"),
        "packages": gig.get("packages"),
        "gig_rating": gig.get("buying_review_rating"),
        "review_count": gig.get("buying_review_rating_count"),
        "position_on_page": position,
        "media_references": refs,
        "categories": {
            key: gig.get(key)
            for key in ("category_id", "sub_category_id", "nested_sub_category_id")
        },
    }


def listing_fields(g):
    """Convenient card fields adapted from the final OpenCode scraper.

    Preserve unknown values as None, including currency. Keep the original
    object separately; never turn deduplication into lost search positions.
    """
    mapping = {
        "placement_type": "type",
        "category_id": "category_id",
        "subcategory_id": "sub_category_id",
        "seller_country": "seller_country",
        "seller_level": "seller_level",
        "seller_display_name": "seller_display_name",
        "avatar_url": "seller_img",
        "price": "price_i",
        "currency": "currency",
        "rating": "buying_review_rating",
        "reviews": "buying_review_rating_count",
        "seller_rating": "seller_rating",
        "is_pro": "is_pro",
        "is_featured": "is_featured",
        "is_fiverr_choice": "is_fiverr_choice",
        "seller_id": "seller_id",
        "seller_online": "seller_online",
        "seller_unavailable": "is_seller_unavailable",
        "seller_languages": "seller_languages",
        "gig_status": "status",
        "nested_subcategory_id": "nested_sub_category_id",
        "description": "description",
        "offer_consultation": "offer_consultation",
        "hourly_rate_raw": "hourly_rate",
        "package_count": "num_of_packages",
        "selected_package_id": "package_i",
        "extra_fast": "extra_fast",
        "packages": "packages",
        "recurring_options": "recurring_options",
        "has_recurring_option": "has_recurring_option",
        "metadata": "metadata",
        "choice_eligibilities": "choice_eligibilities",
    }
    fields = {name: g.get(source) for name, source in mapping.items()}
    fields["seller_url"] = canonical_fiverr_url(g.get("seller_url"), segments=1)
    fields["recommended_package"] = (g.get("packages") or {}).get("recommended")
    fields["media"] = {
        k: g.get(k) for k in ("assets", "attachments", "filtered_delivery_attachments")
    }
    return fields


def card_displays(soup):
    """Match DOM evidence by canonical gig URL, never by neighbouring text."""
    result = defaultdict(deque)
    for card in soup.select(".gig-card-layout"):
        heading = card.select_one(".gig-header")
        if not heading:
            continue
        anchor = heading.find_parent("a", href=True)
        url = canonical_fiverr_url(anchor.get("href")) if anchor else None
        if not url:
            continue
        price_text = None
        for a in card.find_all("a", href=True):
            if canonical_fiverr_url(a["href"]) == url and a != anchor:
                text = a.get_text(" ", strip=True)
                if text and re.search(r"\d", text):
                    price_text = text  # Exact displayed text; do not infer currency from "$".
        images = []
        for img in card.select("img.box-image-ratio"):
            images.append({k: img.get(k) for k in ("src", "srcset", "alt", "width", "height")})
        result[url].append(
            {
                "title": heading.get("title") or heading.get_text(" ", strip=True),
                "price_text": price_text,
                "preview_images": images,
                "text": card.get_text(" ", strip=True),
            }
        )
    return result


def public_page_metadata(data):
    # Public discovery context only: deliberately exclude userData, tokens, request IP, etc.
    keys = (
        "categoryIds",
        "subCategoryData",
        "breadcrumbs",
        "facets",
        "exposedFacets",
        "seoData",
        "displayData",
        "activeFilters",
        "topBarSorting",
    )
    result = {k: data[k] for k in keys if k in data}
    raw = data.get("rawListingData") or {}
    result["raw_listing_metadata"] = {
        k: v
        for k, v in raw.items()
        if k not in ("gigs", "active_experiments", "experiments_to_allocate")
    }
    pagination = (data.get("appData") or {}).get("pagination")
    if pagination and data.get("listingAttributes") is None and data.get("rawListingData") is None:
        result["pagination"] = {
            key: pagination[key]
            for key in ("page", "total", "page_size", "offset")
            if key in pagination
        }
    return result


def media_references(g):
    """Keep provenance of media candidates; do not invent original URLs.

    Carries forward the old portfolio collector's separation of gig media,
    delivered work and unattributed resources, without its browser dependency.
    """
    result = []
    for field, scope in [
        ("assets", "gig_gallery"),
        ("attachments", "gig_gallery"),
        ("filtered_delivery_attachments", "delivered_work"),
    ]:
        for ref in _references(g.get(field), field):
            if not ref["url"].startswith("https://"):
                continue
            path = ref["source_path"]
            result.append(
                {
                    **ref,
                    "scope": scope,
                    "kind": (
                        "video_stream"
                        if path.endswith(".stream_url")
                        else (
                            "image"
                            if any(x in path for x in ("image_url", "cloud_img"))
                            else "unknown"
                        )
                    ),
                    "download_verified": False,
                }
            )
    return result


# Public collector interface


def start_url(query=""):
    if query.startswith("category:"):
        path = query.removeprefix("category:").strip("/")
        if not re.fullmatch(r"[a-zA-Z0-9-]+(?:/[a-zA-Z0-9-]+)*", path):
            raise ParseError("invalid_fiverr_category_path")
        return BASE + "/categories/" + path + "?page=1"
    return BASE + "/search/gigs?" + urlencode({"query": query or "video editing", "page": 1})


def _directory(soup, url, canonical):
    if not canonical or _url(canonical) != _url(url):
        raise ParseError("fiverr_directory_identity_mismatch")
    directory = soup.select_one(".sitemap")
    heading = directory.find("h2") if directory else None
    if not heading or heading.get_text(" ", strip=True) != "Fiverr Gigs ® Directory":
        raise ParseError("fiverr_directory_scope_missing")
    followups, seen = [], set()
    for anchor in directory.select("a[href]"):
        address = _url(anchor["href"])
        parts = urlsplit(urljoin(BASE, anchor["href"]))
        if (
            parts.query
            or parts.fragment
            or not re.fullmatch(
                r"/categories/[a-zA-Z0-9-]+(?:/[a-zA-Z0-9-]+)*", parts.path.rstrip("/")
            )
        ):
            raise ParseError("fiverr_directory_category_invalid")
        # Single-segment verticals are landing pages, not gig listings.
        if len(parts.path.strip("/").split("/")) < 3 or address in seen:
            continue
        seen.add(address)
        followups.append(Request(address + "?page=1"))
    if not followups:
        raise ParseError("fiverr_directory_categories_missing")
    return Page(records=[], followups=followups)


def _detail(data, url, soup=None):
    model = _detail_model(data, url)
    description = data.get("description", {})
    description = description.get("content", "") if isinstance(description, dict) else description
    if not isinstance(description, str):
        raise ParseError("fiverr_description_invalid")
    return Page(
        [
            Record(
                model["id"],
                "gig",
                model["title"],
                _url(url),
                BeautifulSoup(description, "html.parser").get_text("\n", strip=True),
                data={
                    "source": data,
                    "scope": "initial_gig_page",
                    "detail_complete": True,
                    "all_reviews": False,
                    "all_original_media": False,
                    "normalized": model["projection"],
                },
            )
        ],
        portfolio_requests(data, soup),
    )


def _listing(data, url, canonical):
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    try:
        page = int(query.get("page", ["1"])[0])
    except (ValueError, TypeError):
        raise ParseError("fiverr_page_invalid") from None
    if canonical and urlsplit(_url(canonical)).path != urlsplit(_url(url)).path:
        raise ParseError("fiverr_listing_identity_mismatch")
    model = _listing_model(data, page, query.get("query", [_MISSING])[0])
    records = {}
    for row in model["entries"]:
        gid = str(row["gig_id"])
        gig = row["source"]
        if gid not in records:
            records[gid] = Record(
                gid,
                "gig",
                row["title"],
                _url(row["details_url"]),
                data={
                    "source": gig,
                    "scope": "listing_card",
                    "detail_complete": False,
                    "category_ids": data.get("categoryIds", {}),
                    "normalized": card_fields(gig, row["position_on_page"]),
                    "filter_structure": {
                        key: data[key]
                        for key in (
                            "appFilters",
                            "facets",
                            "activeFilters",
                            "topBarSorting",
                            "priceBucketsSkeleton",
                        )
                        if key in data
                    },
                    "reported_total": model["raw"].get(
                        "num_found", model["pagination"].get("total")
                    ),
                    "appearances": [],
                },
            )
        records[gid].data["appearances"].append(
            {
                "page": page,
                "position_on_page": row["position_on_page"],
                "source_path": row["source_path"],
                "source": gig,
            }
        )
    followups = [Request(r.url, "detail") for r in records.values()]
    if model["has_more"]:
        # Page-only navigation is intentional; native offsets remain in saved projections.
        query["page"] = [str(page + 1)]
        query.pop("offset", None)
        address = urlunsplit(
            (parts.scheme, parts.netloc, parts.path, urlencode(query, doseq=True), "")
        )
        _url(address)
        followups.append(Request(address))
    return Page(list(records.values()), followups)


def parse(body, url, kind="listing"):
    _url(url)
    try:
        if urlsplit(url).path.startswith("/portfolio/api/sellers/"):
            return parse_api(body, url, _references)
        data, soup, canonical = _decode(
            body, allow_directory=kind == "listing" and urlsplit(_url(url)).path == "/categories"
        )
        if kind == "listing" and soup is not None and urlsplit(_url(url)).path == "/categories":
            return _directory(soup, url, canonical)
        if kind == "detail":
            if canonical and _url(canonical) != _url(url):
                raise ParseError("fiverr_gig_url_mismatch")
            return _detail(data, url, soup)
        return _listing(data, url, canonical)
    except ParseError:
        raise
    except ValueError as error:
        raise ParseError("fiverr_" + str(error)) from error


# File-chain listing projections


def _minimal_rows(model):
    for row in model["entries"]:
        required(row["source"], "gig_id", row["source_path"], lambda v: type(v) is int and v > 0)
    return [{k: v for k, v in row.items() if k != "source_path"} for row in model["entries"]]


def parse_page(html, query, page):
    """Development contract: four required source fields, no optional-field extraction.

    Complete source objects are retained as opaque archive data for future patches.
    The JSON export has exactly MINIMAL_FIELDS. No DOM tooltip dependency.
    """
    data, _, _ = _decode(html, "search")
    model = _listing_model(data, page, query, strict=True)
    return {
        "parser_version": SEARCH_PARSER_VERSION,
        "field_profile": "minimal-v1",
        "page": page,
        "has_more": model["has_more"],
        "context": {},
        "gigs": _minimal_rows(model),
    }


def parse_page_research(html, query, page):
    """Require the actual search payload; a 200 or empty missing array is not success."""
    data, soup, _ = _decode(html, "search")
    model = _listing_model(data, page, query, strict=True)
    attrs = model["attrs"]
    raw = model["raw"]
    displays = card_displays(soup if soup is not None else BeautifulSoup("", "html.parser"))

    def project(entry, section):
        gig = entry["source"]
        candidates = displays.get(entry["details_url"])
        # Duplicate appearances may have different prices; keep all exact DOM variants.
        display = list(candidates) if candidates else []
        return {
            **{
                key: entry[key]
                for key in (
                    "page",
                    "position_on_page",
                    "gig_id",
                    "details_url",
                    "title",
                    "seller_name",
                    "source_path",
                )
            },
            "section": section,
            **listing_fields(gig),
            "card_displays": display,
            "media_references": media_references(gig),
            "source": gig,
        }

    rows = [project(entry, "search") for entry in model["entries"]]
    supplementary = []
    for li, listing in enumerate(model["listings"]):
        modalities = listing.get("choiceModalities")
        if modalities is None:
            continue
        if not isinstance(modalities, dict):
            raise PageError("invalid_choice_modalities")
        buckets = modalities.get("buckets", [])
        if not isinstance(buckets, list):
            raise PageError("invalid_choice_buckets")
        for bi, bucket in enumerate(buckets):
            if not isinstance(bucket, dict):
                raise PageError("invalid_choice_bucket")
            if not bucket.get("gig"):
                continue
            path = f"listings[{li}].choiceModalities.buckets[{bi}].gig"
            row = project(
                _card_entry(bucket["gig"], page, None, path, require_seller=True), "choice_modality"
            )
            row["position_in_section"] = bi + 1
            row["recommendation_range"] = bucket.get("range")
            supplementary.append(row)
    raw_gigs = raw.get("gigs", [])
    if len(raw_gigs) == len(rows) and all(
        str(r.get("pk_i", r.get("gig_id"))) == str(g["gig_id"]) for r, g in zip(raw_gigs, rows)
    ):
        for native, row in zip(raw_gigs, rows):
            row["raw_search_hit"] = native
    pagination = model["pagination"]
    attribute_value = lambda key, alias: (
        attrs.get(key) if data.get("listingAttributes") is not None else pagination.get(alias)
    )
    raw_value = lambda key, alias: (
        raw.get(key) if data.get("rawListingData") is not None else pagination.get(alias)
    )
    context = {
        "country": data.get("countryCode"),
        "display_currency": data.get("currency"),
        "page_size": attribute_value("pageSize", "page_size"),
        "sort": attrs.get("sortBy"),
        "num_found": raw_value("num_found", "total"),
        "next_page_offset": raw_value("next_page_offset", "offset"),
        "offset": attribute_value("offset", "offset"),
        "language": data.get("assumedLanguage"),
    }
    for row in rows + supplementary:
        row["source_context"] = context
        currency = context["display_currency"]
        row["display_currency"] = currency.get("name") if isinstance(currency, dict) else None
        row["display_price_texts"] = list(
            dict.fromkeys(
                card["price_text"] for card in row["card_displays"] if card.get("price_text")
            )
        )
    return {
        "parser_version": 2,
        "page": page,
        "has_more": model["has_more"],
        "context": context,
        "gigs": rows,
        "supplementary_gigs": supplementary,
        "page_metadata": public_page_metadata(data),
        "raw_search_hits": raw_gigs,
    }


def parse_category(html, category, page):
    category = category_path(category)
    if type(page) is not int or page < 1:
        raise ValueError("invalid_page")
    data, soup, canonical = _decode(html, "category")
    if soup is not None:
        if canonical is None:
            raise PageError("category_identity_missing")
        if category_path(canonical) != category:
            raise PageError("category_identity_mismatch")
    model = _listing_model(data, page, strict=True)
    offset = model["raw"].get("next_page_offset", model["pagination"].get("offset"))
    if (model["has_more"] or offset is not None) and type(offset) is not int:
        raise PageError("invalid_next_offset")
    return {
        "schema_version": 1,
        "kind": "fiverr.category.page",
        "field_profile": "minimal-v1",
        "category_path": category,
        "page": page,
        "has_more": model["has_more"],
        "next_offset": offset,
        "num_found": model["raw"].get("num_found", model["pagination"].get("total")),
        "category_ids": data.get("categoryIds", {}),
        "breadcrumbs": data.get("breadcrumbs", []),
        "gigs": _minimal_rows(model),
    }


# Relational row projection and file CLI


def build_rows(payload, url, oid, *, parser_version=GIG_PARSER_VERSION):
    """Project the canonical detail model to immutable v6 rows without IO."""
    if type(parser_version) is not int or parser_version not in (1, 2, GIG_PARSER_VERSION):
        raise ValueError("unsupported_parser_version")
    # Only historical artifact replay uses v1's declared rating aliases.
    keys = ("value", "score") if parser_version == 1 else ("value", "score", "rating")
    model = _detail_model(
        payload, url, full=True, rating_keys=keys, include_portfolio=parser_version >= 3
    )
    if not isinstance(oid, str) or not oid:
        raise ValueError("invalid_acquisition_id")
    rows = {table: [] for table in TABLE_COLUMNS}

    def add(table, *values):
        row = dict(zip(TABLE_COLUMNS[table], values))
        if len(values) != len(TABLE_COLUMNS[table]):
            raise ValueError("invalid_row_contract")
        rows[table].append(row)
        return row["row_id"]

    def user(path, username, platform_id=None):
        if username is None and platform_id is None:
            return None
        if username is not None and not isinstance(username, str):
            raise ValueError("invalid_username")
        if platform_id is not None:
            platform_id = _identifier(platform_id, "user_id")
        return add(
            "users",
            identity(oid, path),
            oid,
            platform_id,
            username,
            _encode({"username": username, "platform_user_id": platform_id}),
        )

    sid = model["seller_id"]
    gid = model["id"]
    username = model["username"]
    username = username if username is not None else urlsplit(url).path.strip("/").split("/")[0]
    uid = user("seller.user", username, sid)
    seller_row = add(
        "sellers",
        identity(oid, "seller"),
        oid,
        sid,
        uid,
        _encode({"seller_id": sid, "username": username}),
    )
    gig_row = add(
        "gigs",
        identity(oid, "gig"),
        oid,
        gid,
        seller_row,
        url,
        model["title"],
        _encode(payload["packages"]) if payload.get("packages") is not None else None,
        _encode(payload),
    )
    parent = None
    general = payload["general"]
    for category in model["projection"]["categories"]:
        key = category["role"]
        label = {
            "categoryId": "categoryName",
            "subCategoryId": "subCategoryName",
            "nestedSubCategoryId": "nestedSubCategoryName",
        }[key]
        role = {
            "categoryId": "category_id",
            "subCategoryId": "sub_category_id",
            "nestedSubCategoryId": "nested_sub_category_id",
        }[key]
        cat = add(
            "categories",
            identity(oid, "category", role),
            oid,
            category["id"],
            parent,
            category["name"],
            _encode({key: general[key], label: category["name"]}),
        )
        add("gig_categories", identity(cat, "link"), oid, gig_row, cat, role)
        parent = cat
    for index, review in enumerate(model["reviews"]):
        native = review["source"]
        rid = native.get("id")
        if type(rid) not in (str, int) or not str(rid):
            raise ValueError("missing_review_id")
        path = f"reviews[{index}]"
        author = user(path + ".author", review["author"], native.get("user_id"))
        add(
            "reviews",
            identity(oid, path),
            oid,
            str(rid),
            gig_row,
            author,
            review["rating"],
            review["created_at"],
            _encode(native),
        )
    for index, media in enumerate(model["media"]):
        mid = add(
            "media",
            identity(oid, media.get("identity_path", f"gallery[{index}]")),
            oid,
            gig_row,
            media["position"],
            media["scope"],
            media["kind"],
            _encode(media["source"]),
        )
        for ref in media["references"]:
            field = ref["source_path"]
            if "identity_path" not in media and field.split(".")[0].split("[")[0] not in (
                "src",
                "thumbnail",
                "videoSrc",
                "stream_url",
                "media",
            ):
                continue
            add(
                "media_links",
                identity(mid, field),
                oid,
                mid,
                ref["url"],
                field,
                int(ref["requires_resolution"]),
            )
    return rows


def _parse_gig(raw, *, parser_version=GIG_PARSER_VERSION):
    require(raw, RAW)
    return {
        "schema_version": VERSION,
        "kind": PARSED,
        "ok": True,
        **{key: raw[key] for key in ("acquisition_id", "url", "observed_at", "provider")},
        "parser_version": parser_version,
        "raw": deepcopy(raw),
        "tables": build_rows(
            raw.get("payload"), raw["url"], raw["acquisition_id"], parser_version=parser_version
        ),
    }


def parse_gig(input_path, output_path):
    """Read one raw capture and return its immutable, identified parsed filename."""
    raw = require(read_json(input_path), RAW)
    path = artifact_path(output_path, raw, "parsed")
    for _ in range(2):
        prior = read_json(path) if path.exists() else None
        expected = _parse_gig(
            raw, **({"parser_version": prior.get("parser_version")} if prior else {})
        )
        with run_lock(path.parent / ".artifact-write", wait_seconds=30):
            if path.exists():
                current = read_json(path)
                if current.get("parser_version") != expected.get("parser_version"):
                    # A historical v1 artifact may have appeared during independent parsing.
                    # Recompute its compatible projection outside the publication lock.
                    continue
                if current != expected:
                    raise ValueError("artifact_already_exists_with_different_data")
            else:
                write_json(path, expected)
            return path
    raise ValueError("artifact_changed_during_parse")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        print(str(parse_gig(args.input, args.output)))
        return 0
    except Exception as exc:
        return file_cli_error(PARSED, exc, args.output)


if __name__ == "__main__":
    _sys.stdin.reconfigure(encoding="utf-8")
    _sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
