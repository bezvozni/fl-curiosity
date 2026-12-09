"""Gig page: the gig, its seller block, categories, published reviews and media URLs.

Parsing uses the shared decoder and gig model in parsing/page.py (every Fiverr page carries
the same perseus JSON).
"""

from collector.model import ParseError
from collector.storage import Ref, Seen, flag, saving
from collector.kind import Kind
from ..parsing.page import _decode, _detail
from ..urls import gig_url, page_url, seller_name, seller_of_gig


def matches(url):
    try:
        gig_url(url)
    except ParseError:
        return False
    return True


def parse(body, url):
    try:
        data, soup, canonical = _decode(body)
        if canonical and page_url(canonical) != page_url(url):
            raise ParseError("fiverr_gig_url_mismatch")
        page = _detail(data, url, soup)
    except ParseError:
        raise
    except ValueError as error:
        raise ParseError("fiverr_" + str(error)) from error
    record = page.records[0]
    projection = record.data["normalized"]
    return {
        "gig_id": int(record.id),
        "url": record.url,
        "title": record.title,
        "description": record.description,
        "seller": projection["seller"],
        "categories": projection["categories"],
        "packages": projection["packages"],
        "reviews": projection["reviews"],
        "media_references": projection["media_references"],
        "portfolio": projection.get("portfolio"),
        "page": page_fields(data),
        "all_reviews": False,
        "followups": [item.url for item in page.followups],
    }


def page_fields(payload):
    """Facts of the gig page that the shared gig model does not keep: ratings, tags, FAQ."""
    general = payload.get("general") or {}
    overview = (payload.get("overview") or {}).get("gig") or {}
    reviews = payload.get("reviews") or {}
    stars = reviews.get("star_summary") or {}
    attributes = []
    for attribute in (payload.get("description") or {}).get("metadataAttributes") or []:
        if not isinstance(attribute, dict):
            continue
        for option in attribute.get("options") or []:
            # Fiverr leaves null options in the list (seen 07.12.2026): skip them.
            if not isinstance(option, dict):
                continue
            if attribute.get("name") and option.get("value") is not None:
                attributes.append(
                    {
                        "name": attribute["name"],
                        "value": str(option["value"]),
                        "label": option.get("label"),
                    }
                )
    summary = payload.get("aiSummary") or {}
    text = summary.get("summary")
    if isinstance(text, list):
        text = "\n".join(str(line) for line in text)
    return {
        "status": general.get("gigStatus"),
        "is_pro": general.get("isPro"),
        "rating": overview.get("rating", reviews.get("average_valuation")),
        "ratings_count": overview.get("ratingsCount"),
        "rating_communication": stars.get("communication_valuation"),
        "rating_quality": stars.get("quality_of_delivery_valuation"),
        "rating_value": stars.get("value_for_money_valuation"),
        "reviews_count": reviews.get("total_count"),
        "favorites": (payload.get("topNav") or {}).get("gigCollectedCount"),
        "orders_in_queue": overview.get("ordersInQueue"),
        # Package prices are US dollars whatever the page shows: the page's own currency is
        # the visitor's, chosen by the gateway's exit address (EUR, CHF ... on 07.12.2026,
        # with the same numbers and JSON-LD priceCurrency USD; issue #145).
        "currency": "USD",
        "ai_summary": text if summary.get("visible") else None,
        "tags": [
            {"tag_slug": tag["slug"], "name": tag.get("name")}
            for tag in (payload.get("tags") or {}).get("tagsGigList") or []
            if tag.get("slug")
        ],
        "faq": [
            {"question": item.get("question"), "answer": item.get("answer")}
            for item in (payload.get("faq") or {}).get("questionsAndAnswers") or []
        ],
        "attributes": attributes,
    }


CATEGORY_LEVELS = {
    "categoryId": "category",
    "subCategoryId": "subcategory",
    "nestedSubCategoryId": "nested_subcategory",
}
# Each level is its own lookup table (ids repeat across levels), linked to the level above.
PARENT = {"subcategory": "category_id", "nested_subcategory": "subcategory_id"}


def category_ref(level, value, name=None, parent=None):
    """The lookup row of one category level: category, subcategory or nested_subcategory."""
    row = {level + "_id": int(value), "name": name}
    if level in PARENT:
        row[PARENT[level]] = int(parent) if parent is not None else None
    return Ref(level, row)


def records(data):
    """The gig: its seller, categories, packages, tags, FAQ and media."""
    gig_id = data["gig_id"]
    page = data["page"]
    # The page's seller block now and then has no username (3 of 15k gigs, 07.12.2026); the
    # gig URL always names the seller.
    username = data["seller"].get("username") or seller_name(data["url"])
    items = []
    levels = {}
    for item in data["categories"]:
        level = CATEGORY_LEVELS[item["role"]]
        levels[level] = int(item["id"])
        items.append(category_ref(level, item["id"], item["name"], item["parent_id"]))
    packages, features = [], []
    for package in (data["packages"] or {}).get("packageList") or []:
        number = package.get("id")
        fast = package.get("extraFast") or {}
        revisions = package.get("revisions")
        if isinstance(revisions, dict):
            # {'name': 'modifications', 'included': True, 'value': 2, ...} (07.12.2026)
            revisions = revisions.get("value") if revisions.get("included") else 0
        packages.append(
            {
                "package_no": number,
                "title": package.get("title"),
                "description": package.get("description"),
                "price_cents": package.get("price"),
                "delivery_hours": package.get("duration"),
                "revisions": revisions if type(revisions) is int else None,
                "extra_fast_price_cents": fast.get("price"),
                "extra_fast_hours": fast.get("duration"),
            }
        )
        for position, feature in enumerate(package.get("features") or [], 1):
            value = feature.get("value")
            features.append(
                {
                    "package_no": number,
                    "position": position,
                    "name": feature.get("name"),
                    "label": feature.get("label"),
                    "type": feature.get("type"),
                    "included": flag(feature.get("included")),
                    "value": int(value) if isinstance(value, (int, float)) else None,
                    "extra_price_cents": feature.get("price"),
                    "extra_hours": feature.get("duration"),
                }
            )
    prices = [package["price_cents"] for package in packages if package["price_cents"]]
    for tag in page["tags"]:
        items.append(Ref("tag", tag))
    media: list = []
    for reference in data["media_references"]:
        url = reference.get("url")
        if isinstance(url, str) and url and not reference.get("requires_resolution"):
            media.append({"position": len(media) + 1, "scope": reference.get("scope"), "url": url})
    row = {
        "seller_username": username,
        "url": data["url"],
        "status": page["status"],
        "title": data["title"],
        "description": data["description"],
        "category_id": levels.get("category"),
        "subcategory_id": levels.get("subcategory"),
        "nested_subcategory_id": levels.get("nested_subcategory"),
        "rating": page["rating"],
        "ratings_count": page["ratings_count"],
        "rating_communication": page["rating_communication"],
        "rating_quality": page["rating_quality"],
        "rating_value": page["rating_value"],
        "reviews_count": page["reviews_count"],
        "favorites": page["favorites"],
        "orders_in_queue": page["orders_in_queue"],
        "is_pro": flag(page["is_pro"]),
        "currency": page["currency"],
        "min_price_cents": min(prices) if prices else None,
        "ai_summary": page["ai_summary"],
    }
    lists = {
        "gig_package": packages,
        "gig_package_feature": features,
        "gig_tag": [
            {"position": n, "tag_slug": tag["tag_slug"]} for n, tag in enumerate(page["tags"], 1)
        ],
        "gig_faq": [{"position": n, **item} for n, item in enumerate(page["faq"], 1)],
        "gig_attribute": list({(a["name"], a["value"]): a for a in page["attributes"]}.values()),
        "gig_media": media,
    }
    # The gig page's reviews are not saved: the seller reviews API gives the same reviews with
    # other order details (repeat buyer, price range), and two sources would flip versions.
    items.append(Seen("gig", gig_id, row, lists))
    return items


save = saving(records)


def leads_to(data):
    # The seller's portfolio API routes and profile; the profile leads to all the seller's
    # reviews, so the reviews this page leaves out are collected from there.
    return [*data["followups"], seller_of_gig(data["url"])]


def complete(data):
    # Fiverr publishes only the first reviews on the gig page; the page itself is complete.
    return True


KIND = Kind("gig", "detail", matches, parse, save, leads_to, complete)
