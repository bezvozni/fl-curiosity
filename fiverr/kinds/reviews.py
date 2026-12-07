"""Seller reviews API: every review of a seller, all gigs, one page after another.

The seller profile leads to the first page; each page leads to the next while Fiverr says
has_next. A review without its gig id is not saved (a review is keyed with its gig).
"""

from ...model import ParseError
from ...results import Seen
from ...results import saving
from ...kind import Kind
from ..parsing.page import parse_reviews_api
from ..urls import reviews_user, seller_reviews_url


def flag(value):
    return None if value is None else int(bool(value))


def review_records(review, gig_id):
    """One review (its gig first); nothing when it has no id or gig to key it by."""
    if not review["id"] or gig_id is None:
        return []
    source = review.get("source") or {}
    response = source.get("seller_response") or {}
    end = source.get("price_range_end")
    row = {
        "gig_id": int(gig_id),
        "reviewer": review["author"],
        "reviewer_country_code": source.get("reviewer_country_code"),
        "reviewer_country": source.get("reviewer_country"),
        "rating": review["rating"],
        "comment": review["comment"],
        "comment_language": source.get("comment_language"),
        "created_at": review["created_at"],
        "order_price_range": source.get("order_price_range_usd") or source.get("order_price_range"),
        "order_price_max_cents": round(end * 100) if isinstance(end, (int, float)) else None,
        "order_days": source.get("order_duration_in_days"),
        "repeat_buyer": flag(source.get("repeat_buyer")),
        "business_buyer": flag(source.get("is_business")),
        "cancelled_order": flag(source.get("is_cancelled_order")),
        "has_work_sample": flag(source.get("work_sample")) if "work_sample" in source else None,
        "seller_response": response.get("comment"),
        "seller_response_at": response.get("created_at"),
    }
    return [Seen("review", review["id"], row)]


def matches(url):
    try:
        reviews_user(url)
    except ParseError:
        return False
    return True


def parse(body, url):
    data = parse_reviews_api(body, url)
    data["user_id"] = reviews_user(url)
    data["url"] = url
    # A later page names the review it follows (last_review_id); the first page does not.
    data["cursor"] = "last_review_id=" in url
    data["next"] = None
    if data["has_next"]:
        last = data["reviews"][-1]["source"]
        data["next"] = seller_reviews_url(data["user_id"], last)
        if data["next"] == url:
            raise ParseError("fiverr_reviews_cursor_repeated")
    return data


def records(data):
    items = []
    for review in data["reviews"]:
        items.extend(review_records(review, review["gig_id"]))
    return items


save = saving(records)


def leads_to(data):
    return [data["next"]] if data["next"] else []


def complete(data):
    return all(review["gig_id"] is not None for review in data["reviews"])


KIND = Kind("reviews", "detail", matches, parse, save, leads_to, complete)
