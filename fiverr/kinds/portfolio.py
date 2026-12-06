"""Seller portfolio API: the index of a seller's projects and each project with its media.

Routes: /portfolio/api/sellers/<username>/portfolio (index, with the first project in full)
and .../portfolio/<project id> (one project). Parsing is in parsing/portfolio.py.
"""

from urllib.parse import urlsplit

from ...snapshots import content_hash, encode
from ..db.core import media_urls, seller_name, snapshot
from ...kind import Kind
from ..parsing.page import parse as parse_page

UPSERT_PROJECT = """
INSERT INTO portfolio_projects(project_id,username,url,title,data_json,content_hash,
    first_seen_at,observed_at,last_seen_at)
VALUES(?,?,?,?,?,?,?,?,?)
ON CONFLICT(project_id) DO UPDATE SET
    title=excluded.title,
    data_json=CASE WHEN portfolio_projects.observed_at > excluded.observed_at
        THEN portfolio_projects.data_json ELSE excluded.data_json END,
    content_hash=CASE WHEN portfolio_projects.observed_at > excluded.observed_at
        THEN portfolio_projects.content_hash ELSE excluded.content_hash END,
    observed_at=max(portfolio_projects.observed_at, excluded.observed_at),
    first_seen_at=min(portfolio_projects.first_seen_at, excluded.first_seen_at),
    last_seen_at=max(portfolio_projects.last_seen_at, excluded.last_seen_at)
"""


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


def save(db, data, observed_at):
    saved = {"projects": 0, "media": 0}
    index = data["index"]
    if index is not None:
        seller_name(db, index["username"], None, observed_at)
        summary = {key: value for key, value in index.items() if key != "media_references"}
        snapshot(db, "portfolio", index["username"], summary, observed_at)
    for project in data["projects"]:
        seller_name(db, project["username"], None, observed_at)
        value = {
            "title": project["title"],
            "description": project["description"],
            **{k: v for k, v in project["data"].items() if k != "media_references"},
        }
        db.execute(
            UPSERT_PROJECT,
            (
                project["project_id"],
                project["username"],
                project["url"],
                project["title"],
                encode(value),
                content_hash(value),
                observed_at,
                observed_at,
                observed_at,
            ),
        )
        snapshot(db, "portfolio_project", project["project_id"], value, observed_at)
        saved["media"] += media_urls(
            db,
            "portfolio_project",
            project["project_id"],
            project["data"]["media_references"],
            observed_at,
        )
        saved["projects"] += 1
    return saved


def leads_to(data):
    return list(data["followups"])


def complete(data):
    return bool(data["complete"])


KIND = Kind("portfolio", "detail", matches, parse, save, leads_to, complete)
