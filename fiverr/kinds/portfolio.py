"""Seller portfolio API: the index of a seller's projects and each project with its media.

Routes: /portfolio/api/sellers/<username>/portfolio (index, with the first project in full)
and .../portfolio/<project id> (one project). Parsing is in parsing/portfolio.py.
"""

from urllib.parse import urlsplit

from ...results import Link, Seen
from ..db.core import saving
from ...kind import Kind
from ..parsing.page import parse as parse_page


def matches(url):
    return urlsplit(url).path.startswith("/portfolio/api/sellers/")


def parse(body, url):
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
        "index": index,
        "projects": projects,
        "complete": page.complete,
        "followups": [item.url for item in page.followups],
    }


def records(data):
    """The seller's portfolio index and each project with links to its media."""
    items = []
    index = data["index"]
    if index is not None:
        summary = {key: value for key, value in index.items() if key != "media_references"}
        items.append(Seen("seller", index["username"]))
        items.append(Seen("portfolio", index["username"], summary))
    for project in data["projects"]:
        key = project["project_id"]
        value = {
            "url": project["url"],
            "title": project["title"],
            "description": project["description"],
            **{k: v for k, v in project["data"].items() if k != "media_references"},
        }
        items.append(Seen("seller", project["username"]))
        items.append(Seen("portfolio_project", key, value))
        items.append(Link("portfolio_project", key, "seller", "seller", project["username"]))
        for reference in project["data"]["media_references"]:
            if isinstance(reference.get("url"), str) and reference["url"]:
                rel = reference.get("scope") or "media"
                items.append(Link("portfolio_project", key, rel, "file", reference["url"]))
    return items


save = saving(records)


def leads_to(data):
    return list(data["followups"])


def complete(data):
    return bool(data["complete"])


KIND = Kind("portfolio", "detail", matches, parse, save, leads_to, complete)
