"""Projects feed of the public API: the newest open projects, 50 a page, as structured JSON.

The API gives a project's facts in their native types (budget with currency, skills, tags,
status, employer, dates), so a project row comes from here; the project page adds the bids.
Each page leads to the next page of the feed (links.next).
"""

import json
from urllib.parse import urlsplit

from collector.kind import Kind
from collector.model import ParseError
from collector.storage import Ref, Seen, flag, saving
from ..fields import cents, utc
from ..urls import feed_page, profile, project_url


def matches(url):
    try:
        feed_page(url)
    except ValueError:
        return False
    return True


def location(value):
    """{'country': {'name': ...}, 'city': {'name': ...}} -> 'city, country'."""
    if not isinstance(value, dict):
        return value if isinstance(value, str) else None
    names = [
        (value.get(part) or {}).get("name")
        for part in ("city", "country")
        if isinstance(value.get(part), dict)
    ]
    return ", ".join(name for name in names if name) or None


def project(item):
    """One API project resource -> the facts the database keeps of it."""
    attributes = item.get("attributes")
    if item.get("type") != "project" or not isinstance(attributes, dict):
        raise ParseError("freelancehunt_feed_item_not_project")
    web = ((item.get("links") or {}).get("self") or {}).get("web")
    try:
        url, project_id = project_url(web)
    except ValueError:
        raise ParseError("freelancehunt_feed_item_without_page") from None
    if project_id != item.get("id"):
        raise ParseError("freelancehunt_feed_item_identity_mismatch")
    budget = attributes.get("budget") or {}
    status = attributes.get("status") or {}
    employer = attributes.get("employer") or {}
    freelancer = attributes.get("freelancer") or {}
    return {
        "project_id": project_id,
        "url": url,
        "title": attributes.get("name"),
        "description": attributes.get("description"),
        "status": {"status_id": status.get("id"), "name": status.get("name")},
        "budget_cents": cents(budget.get("amount")),
        "currency": budget.get("currency"),
        "safe_type": attributes.get("safe_type"),
        "is_premium": flag(attributes.get("is_premium")),
        "is_remote_job": flag(attributes.get("is_remote_job")),
        "is_personal": flag(attributes.get("is_personal")),
        "location": location(attributes.get("location")),
        "employer_login": employer.get("login"),
        "freelancer_login": freelancer.get("login"),
        "published_at": utc(attributes.get("published_at")),
        "expires_at": utc(attributes.get("expired_at")),
        "skills": [
            {"skill_id": skill["id"], "name": skill.get("name")}
            for skill in attributes.get("skills") or []
            if isinstance(skill, dict) and isinstance(skill.get("id"), int)
        ],
        "tags": [
            {"tag_id": tag["id"], "name": tag.get("name")}
            for tag in attributes.get("tags") or []
            if isinstance(tag, dict) and isinstance(tag.get("id"), int)
        ],
        "updates": [
            {"published_at": utc(update.get("published_at")), "description": update["description"]}
            for update in attributes.get("updates") or []
            if isinstance(update, dict) and update.get("description")
        ],
    }


def parse(body, url):
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError):
        raise ParseError("freelancehunt_feed_not_json") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ParseError("freelancehunt_feed_without_data")
    following = (payload.get("links") or {}).get("next")
    if following is not None:
        try:
            feed_page(following)
        except ValueError:
            raise ParseError("freelancehunt_feed_next_unexpected") from None
        if urlsplit(following).query == urlsplit(url).query:
            raise ParseError("freelancehunt_feed_next_repeated")
    return {
        "url": url,
        "page": feed_page(url),
        "projects": [project(item) for item in payload["data"]],
        "next_url": following,
    }


def records(data):
    items: list[Ref | Seen] = []
    for item in data["projects"]:
        if item["status"]["status_id"] is not None:
            items.append(Ref("project_status", item["status"]))
        items.extend(Ref("skill", skill) for skill in item["skills"])
        items.extend(Ref("tag", tag) for tag in item["tags"])
        row = {
            key: item[key]
            for key in (
                "url",
                "title",
                "description",
                "budget_cents",
                "currency",
                "safe_type",
                "is_premium",
                "is_remote_job",
                "is_personal",
                "location",
                "employer_login",
                "freelancer_login",
                "published_at",
                "expires_at",
            )
        }
        row["status_id"] = item["status"]["status_id"]
        row["updates_count"] = len(item["updates"])
        lists = {
            "project_skill": [
                {"position": n, "skill_id": skill["skill_id"]}
                for n, skill in enumerate(item["skills"])
            ],
            "project_tag": [
                {"position": n, "tag_id": tag["tag_id"]} for n, tag in enumerate(item["tags"])
            ],
            "project_update": [
                {"position": n, **update} for n, update in enumerate(item["updates"])
            ],
        }
        items.append(Seen("project", item["project_id"], row, lists))
    return items


save = saving(records)


def leads_to(data):
    """Every project page and employer profile of the page, and the next feed page."""
    urls = []
    for item in data["projects"]:
        urls.append(item["url"])
        if item["employer_login"]:
            urls.append(profile(item["employer_login"], "employer"))
    if data["next_url"]:
        urls.append(data["next_url"])
    return urls


KIND = Kind(
    kind="feed",
    task="listing",
    matches=matches,
    parse=parse,
    save=save,
    leads_to=leads_to,
    complete=lambda data: True,
)
