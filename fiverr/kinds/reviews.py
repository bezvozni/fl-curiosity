"""Seller reviews API: every review of a seller, all gigs, one page after another.

The seller profile leads to the first page; each page leads to the next while Fiverr says
has_next. A review without its gig id is not saved (a review is keyed with its gig).
"""

from ...model import ParseError
from ...results import Link, Seen
from ..db.core import saving
from ...kind import Kind
from ..parsing.page import parse_reviews_api
from ..urls import reviews_user, seller_reviews_url


def review_records(review, gig_id):
    """One review and its gig; nothing when it has no id or gig to key it by."""
    if not review["id"] or gig_id is None:
        return []
    value = {key: review[key] for key in ("author", "rating", "comment", "created_at")}
    value["gig_id"] = int(gig_id)
    value["source"] = review["source"]
    return [
        Seen("review", review["id"], value),
        Seen("gig", int(gig_id)),
        Link("review", review["id"], "gig", "gig", int(gig_id)),
    ]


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
