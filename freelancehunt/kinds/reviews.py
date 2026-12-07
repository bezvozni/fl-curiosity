"""Reviews endpoint of a profile: one page of reviews as JSON, the next page after it.

The site's own script asks /profile/dofetchreviews/about/<employer|developer>/profile/<id>
?page=N with an XHR header (fetch.py sends it). A review on an employer's page is about the
employer (written by the freelancer) and the other way round.
"""

import json

from ...kind import Kind
from ...model import ParseError
from ...results import Seen
from ...results import saving
from ..fields import cents, flag, utc
from ..urls import reviews_page, reviews_url

ABOUT = {"employer": "employer", "developer": "freelancer"}


def matches(url):
    try:
        reviews_page(url)
    except ValueError:
        return False
    return True


def person(value):
    return value.get("login") if isinstance(value, dict) else None


def review(item, about, owner):
    if not isinstance(item, dict) or not isinstance(item.get("reviewId"), int):
        raise ParseError("freelancehunt_review_without_id")
    side = item.get("employer" if about == "employer" else "freelancer")
    if not isinstance(side, dict) or side.get("id") != owner:
        raise ParseError("freelancehunt_review_of_another_profile")
    budget = item.get("budget") or {}
    project_id = item.get("projectId")
    return {
        "review_id": item["reviewId"],
        "about": about,
        "counter_review_id": item.get("counterReviewId"),
        "project_id": project_id if isinstance(project_id, int) and project_id > 0 else None,
        "project_title": item.get("name"),
        "project_status": item.get("statusName"),
        "safe_type": item.get("safeType"),
        "budget_cents": cents(budget.get("amount")),
        "currency": budget.get("currencyCode"),
        "is_contest": flag(item.get("isContest")),
        "is_personal_project": flag(item.get("isPersonalProject")),
        "is_pending": flag(item.get("isPending")),
        "employer_login": person(item.get("employer")),
        "freelancer_login": person(item.get("freelancer")),
        "grade": item.get("grade"),
        "comment": item.get("reviewComment"),
        "comment_language": item.get("reviewSourceLang"),
        "created_at": utc(item.get("reviewTime")),
    }


def parse(body, url):
    role, owner, page = reviews_page(url)
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError):
        raise ParseError("freelancehunt_reviews_not_json") from None
    if (
        not isinstance(payload, dict)
        or payload.get("ok") is not True
        or not isinstance(payload.get("items"), list)
        or not isinstance(payload.get("pageCount"), int)
    ):
        raise ParseError("freelancehunt_reviews_unexpected_shape")
    about = ABOUT[role]
    following = reviews_url(role, owner, page + 1) if page < payload["pageCount"] else None
    return {
        "url": url,
        "page": page,
        "total": payload.get("totalItemCount"),
        "reviews": [review(item, about, owner) for item in payload["items"]],
        "next_url": following,
    }


def records(data):
    items = []
    for item in data["reviews"]:
        row = {key: value for key, value in item.items() if key != "review_id"}
        items.append(Seen("review", item["review_id"], row))
    return items


save = saving(records)


def leads_to(data):
    return [data["next_url"]] if data["next_url"] else []


KIND = Kind(
    kind="reviews",
    task="detail",
    matches=matches,
    parse=parse,
    save=save,
    leads_to=leads_to,
    complete=lambda data: bool(data["reviews"]) or data["total"] == 0,
)
