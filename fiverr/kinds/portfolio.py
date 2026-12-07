"""Seller portfolio API: the index of a seller's projects and each project with its media.

Routes: /portfolio/api/sellers/<username>/portfolio (index, with the first project in full)
and .../portfolio/<project id> (one project). Parsing is in parsing/portfolio.py.
"""

from datetime import datetime, timezone
from urllib.parse import urlsplit

from ...results import Ref, Seen
from ...results import saving
from ...kind import Kind
from ..parsing.page import parse as parse_page
from ..urls import NO_PORTFOLIO


def matches(url):
    return urlsplit(url).path.startswith("/portfolio/api/sellers/")


def parse(body, url):
    if body == NO_PORTFOLIO:
        # The adapter's 404 of the index (fetch.py): this seller has no portfolio.
        return {
            "url": url,
            "username": urlsplit(url).path.split("/")[4],
            "has_portfolio": False,
            "index": None,
            "projects": [],
            "complete": True,
            "followups": [],
        }
    page = parse_page(body, url, "detail")
    index, projects = None, []
    for record in page.records:
        if record.kind == "seller_portfolio":
            index = {key: value for key, value in record.data.items() if key != "media_references"}
            index["media_references"] = record.data["media_references"]
        elif record.kind == "portfolio_project":
            projects.append(
                {
                    "project_id": record.id.split(":", 1)[1],
                    "username": record.data["username"],
                    "url": record.url,
                    "title": record.title,
                    "description": record.description,
                    "data": record.data,
                }
            )
    return {
        "url": url,
        "username": urlsplit(url).path.split("/")[4],
        "has_portfolio": True,
        "index": index,
        "projects": projects,
        "complete": page.complete,
        "followups": [item.url for item in page.followups],
    }


def project_records(project):
    """One portfolio project: its version with media items and industries; the lookups."""
    native = project["data"].get("source") or {}
    price = (native.get("price") or {}).get("amount")
    subcategories = native.get("subCategoryIds") or []
    started = native.get("projectStartedAt")
    items = []
    refs = []
    for item in (native.get("items") or {}).get("nodes") or []:
        attachment = item.get("attachment") or {}
        size = attachment.get("metadata") or {}
        items.append(
            {
                "position": len(items) + 1,
                "item_id": item.get("id"),
                "content_type": attachment.get("contentType"),
                "preview_url": attachment.get("previewUrl"),
                "media_url": attachment.get("mediaUrl") or attachment.get("pdfOpenUrl"),
                "width": size.get("width"),
                "height": size.get("height"),
            }
        )
    industries = []
    for industry in native.get("industries") or []:
        if industry.get("id") and industry["id"] not in industries:
            refs.append(
                Ref("industry", {"industry_id": industry["id"], "name": industry.get("name")})
            )
            industries.append(industry["id"])
    row = {
        "seller_username": project["username"],
        "title": project["title"],
        "description": project["description"],
        "source": native.get("source"),
        "price_cents": round(float(price) * 100) if price not in (None, "") else None,
        "duration": native.get("duration"),
        "started_at": (
            datetime.fromtimestamp(started, timezone.utc).isoformat()
            if type(started) is int
            else None
        ),
        "subcategory_id": subcategories[0] if subcategories else None,
        "items": (native.get("items") or {}).get("totalCount"),
    }
    lists = {
        "portfolio_item": items,
        "portfolio_industry": [{"industry_id": value} for value in industries],
    }
    return [*refs, Seen("portfolio_project", project["project_id"], row, lists)]


def records(data):
    """The seller's portfolio (or that there is none) from the index; each project of a page."""
    items = []
    if data["index"] is not None or not data["has_portfolio"]:
        total = (data["index"] or {}).get("projects_total")
        row = {
            "has_portfolio": int(data["has_portfolio"]),
            "projects": total if data["has_portfolio"] else 0,
        }
        items.append(Seen("seller_portfolio", data["username"], row))
    for project in data["projects"]:
        items.extend(project_records(project))
    return items


save = saving(records)


def leads_to(data):
    return list(data["followups"])


def complete(data):
    return bool(data["complete"])


KIND = Kind("portfolio", "detail", matches, parse, save, leads_to, complete)
