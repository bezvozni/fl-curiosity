"""Seller reviews API: every review of a seller, all gigs, one page after another.

The seller profile leads to the first page; each page leads to the next while Fiverr says
has_next. A review without its gig id stays only in the raw page (reviews.gig_id is required).
"""

from ...model import ParseError
from ...snapshots import content_hash, encode
from ..db.core import snapshot
from ...kind import Kind
from ..parsing.page import parse_reviews_api
from ..urls import reviews_user, seller_reviews_url

UPSERT_REVIEW = """
INSERT INTO reviews(review_id,gig_id,author,rating,created_at,data_json,content_hash,
    first_seen_at,observed_at,last_seen_at)
VALUES(?,?,?,?,?,?,?,?,?,?)
ON CONFLICT(review_id) DO UPDATE SET
    author=excluded.author, rating=excluded.rating, created_at=excluded.created_at,
    data_json=CASE WHEN reviews.observed_at > excluded.observed_at THEN reviews.data_json
        ELSE excluded.data_json END,
    content_hash=CASE WHEN reviews.observed_at > excluded.observed_at THEN reviews.content_hash
        ELSE excluded.content_hash END,
    observed_at=max(reviews.observed_at, excluded.observed_at),
    first_seen_at=min(reviews.first_seen_at, excluded.first_seen_at),
    last_seen_at=max(reviews.last_seen_at, excluded.last_seen_at)
"""


def save_review(db, review, gig_id, observed_at):
    """Upsert one review and journal it; 0 when it has no id or gig to key it by."""
    if not review["id"] or gig_id is None:
        return 0
    value = {key: review[key] for key in ("author", "rating", "comment", "created_at")}
    value["gig_id"] = int(gig_id)
    value["source"] = review["source"]
    created = review["created_at"]
    db.execute(
        UPSERT_REVIEW,
        (
            review["id"],
            int(gig_id),
            review["author"],
            review["rating"],
            str(created) if created is not None else None,
            encode(value),
            content_hash(value),
            observed_at,
            observed_at,
            observed_at,
        ),
    )
    snapshot(db, "review", review["id"], value, observed_at)
    return 1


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


def save(db, data, observed_at):
    saved = 0
    for review in data["reviews"]:
        saved += save_review(db, review, review["gig_id"], observed_at)
    return {"reviews": saved, "without_gig": len(data["reviews"]) - saved}


def leads_to(data):
    return [data["next"]] if data["next"] else []


def complete(data):
    return all(review["gig_id"] is not None for review in data["reviews"])


KIND = Kind("reviews", "detail", matches, parse, save, leads_to, complete)
