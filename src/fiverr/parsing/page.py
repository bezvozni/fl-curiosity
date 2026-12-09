"""The shared Fiverr decoder: perseus JSON of a page, gig and listing models, media references.

kinds/ parse their pages on top of it; parse() is the canonical Page of fiverr.parse().
Keep source pointers and partial coverage. A reference is never a downloaded file.
Optional zero, false, null and empty values retain their original meaning.
"""

import json
import re
from typing import NoReturn
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit
from bs4 import BeautifulSoup
from collector.model import Page, ParseError, Record, Request
from ..urls import BASE, canonical_fiverr_url, page_url
from .portfolio import parse_api, portfolio_media, portfolio_requests, portfolio_summary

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


def _decode(body, role=None, allow_directory=False):
    text = body.decode("utf-8-sig") if isinstance(body, bytes) else body
    soup, canonical = None, None

    def fail(code) -> NoReturn:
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
        script = soup.find("script", id="perseus-initial-props")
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


def review_rows(reviews, gid=None, rating_keys=("value", "score", "rating")):
    """Reviews as Fiverr lists them on a gig page or in the seller reviews API.

    gid: the gig of the page; None for the seller API, where each review names its own gig.
    """
    if not isinstance(reviews, list):
        raise ValueError("invalid_reviews")
    normalized = []
    for review in reviews:
        _object(review, "review")
        if gid is not None and review.get("gig_id") is not None and str(review["gig_id"]) != gid:
            raise ValueError("review_gig_mismatch")
        rating = next((review[k] for k in rating_keys if review.get(k) is not None), None)
        if rating is not None and (type(rating) not in (int, float) or not 0 <= rating <= 5):
            raise ValueError("invalid_review_rating")
        at = review.get("created_at")
        if at is not None and type(at) not in (str, int, float):
            raise ValueError("invalid_review_created_at")
        own = review.get("gig_id")
        normalized.append(
            {
                "id": str(review["id"]) if review.get("id") is not None else None,
                "gig_id": _identifier(own, "review_gig_id") if own is not None else gid,
                "author": review.get("username"),
                "rating": float(rating) if rating is not None else None,
                "comment": review.get("comment"),
                "created_at": at,
                "source": review,
            }
        )
    return normalized


def parse_reviews_api(body, url):
    """One page of the seller reviews API: its reviews and whether another page follows.

    Accepts the block either at the top level or under "reviews", as on the gig page; any
    other shape is an unknown schema, never an empty page.
    """
    try:
        source = json.loads(body)
    except (TypeError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ParseError("fiverr_reviews_json_invalid") from error
    block = source.get("reviews") if isinstance(source, dict) else None
    if isinstance(block, dict):
        source = block
    if not isinstance(source, dict) or not isinstance(source.get("reviews"), list):
        raise ParseError("fiverr_reviews_unknown_schema")
    more = source.get("has_next")
    if type(more) is not bool:
        raise ParseError("fiverr_reviews_unknown_schema")
    try:
        rows = review_rows(source["reviews"])
    except ValueError as error:
        raise ParseError("fiverr_" + str(error)) from error
    if more and (not rows or rows[-1]["id"] is None):
        raise ParseError("fiverr_reviews_cursor_missing")
    total = source.get("total_count")
    return {
        "reviews": rows,
        "has_next": more,
        "total_count": total if type(total) is int else None,
        "source": {key: value for key, value in source.items() if key != "reviews"},
    }


def _detail_model(payload, url=None):
    general = _object(_object(payload, "payload").get("general"), "general")
    gid = _identifier(general.get("gigId"), "gigId")
    title = general.get("gigTitle")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("missing_gigTitle")
    sid = (
        _identifier(general.get("sellerId"), "sellerId")
        if general.get("sellerId") is not None
        else None
    )
    seller = _optional_object(payload.get("seller"), "seller")
    user = _optional_object(seller.get("user"), "seller_user")
    if user.get("id") is not None and sid is not None and str(user["id"]) != sid:
        raise ValueError("seller_identity_mismatch")
    username = user.get("name")
    if username is not None and not isinstance(username, str):
        raise ValueError("invalid_username")
    if url is not None:
        address = canonical_fiverr_url(url)
        if not address:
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
    normalized = review_rows(block.get("reviews", []), gid)
    gallery = _optional_object(payload.get("gallery"), "gallery")
    slides = gallery.get("slides", [])
    if not isinstance(slides, list):
        raise ValueError("invalid_gallery_slides")
    media = []
    references: list = []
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
            refs.extend(_references(child, key, False))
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
        "portfolio": portfolio_summary(payload),
    }
    return {
        "id": gid,
        "title": title,
        "seller_id": sid,
        "username": username,
        "reviews": normalized,
        "media": media,
        "projection": projection,
    }


def _card_entry(gig, page, position, source_path):
    def text(value):
        return isinstance(value, str) and bool(value.strip())

    if not isinstance(gig, dict):
        raise PageError("invalid_field:" + source_path)
    gid = gig.get("gig_id", gig.get("gigId"))
    if not isinstance(gid, (str, int)) or not str(gid).isdigit() or int(gid) < 1:
        raise PageError("invalid_field:" + source_path + ".gig_id")
    title = required(gig, "title", source_path, text)
    seller = gig.get("seller_name")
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


def _listing_model(data, page, query=_MISSING):
    if type(page) is not int or page < 1:
        raise PageError("invalid_page")
    if query is not _MISSING:
        observed = data.get("listingQuery")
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
    entries: list = []
    for li, listing in enumerate(listings):
        path = f"listings[{li}]"
        if not isinstance(listing, dict):
            raise PageError("invalid_field:" + path)
        for gi, gig in enumerate(required(listing, "gigs", path, lambda v: isinstance(v, list))):
            entries.append(_card_entry(gig, page, len(entries) + 1, path + f".gigs[{gi}]"))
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


def card_fields(gig, position):
    refs: list = []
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


def _directory(soup, url, canonical):
    if not canonical or page_url(canonical) != page_url(url):
        raise ParseError("fiverr_directory_identity_mismatch")
    directory = soup.select_one(".sitemap")
    heading = directory.find("h2") if directory else None
    if not heading or heading.get_text(" ", strip=True) != "Fiverr Gigs ® Directory":
        raise ParseError("fiverr_directory_scope_missing")
    followups, seen = [], set()
    for anchor in directory.select("a[href]"):
        address = page_url(anchor["href"])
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
                page_url(url),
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
    if canonical and urlsplit(page_url(canonical)).path != urlsplit(page_url(url)).path:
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
                page_url(row["details_url"]),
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
        page_url(address)
        followups.append(Request(address))
    return Page(list(records.values()), followups)


def parse(body, url, kind="listing"):
    page_url(url)
    try:
        if urlsplit(url).path.startswith("/portfolio/api/sellers/"):
            return parse_api(body, url, _references)
        data, soup, canonical = _decode(
            body,
            allow_directory=kind == "listing" and urlsplit(page_url(url)).path == "/categories",
        )
        if kind == "listing" and soup is not None and urlsplit(page_url(url)).path == "/categories":
            return _directory(soup, url, canonical)
        if kind == "detail":
            if canonical and page_url(canonical) != page_url(url):
                raise ParseError("fiverr_gig_url_mismatch")
            return _detail(data, url, soup)
        return _listing(data, url, canonical)
    except ParseError:
        raise
    except ValueError as error:
        raise ParseError("fiverr_" + str(error)) from error
