"""Сохраняет данные проектов, заказчиков, фрилансеров и ставок в SQLite."""

import argparse
import json
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from .save_files import save_work_links, save_files, attachment_snapshot, ROOT
from .save_receipts import SaveReceipt
from .project_categories import (
    save_project_categories,
    known_project_categories,
    migrate_project_categories,
)

from ..paths import FREELANCEHUNT_DATA

DATABASE = FREELANCEHUNT_DATA / "freelancehunt.sqlite"


def profile_url(url, role):
    parsed = urlsplit(url)
    parts = parsed.path.strip("/").split("/")
    if parts[0] in ("ua", "ru", "en"):
        parts = parts[1:]
    if (
        parsed.scheme != "https"
        or parsed.netloc != "freelancehunt.com"
        or len(parts) != 2
        or parts[0] != role
        or not parts[1].endswith(".html")
    ):
        raise ValueError("Invalid profile URL")
    return urlunsplit(("https", parsed.netloc, "/" + "/".join(parts), "", ""))


def save_project(projects, database=DATABASE, *, root=ROOT, acquisition_id=None):
    """Добавляет результаты shot_project одной транзакцией; возвращает количество записей."""
    counts = {"projects": 0, "employers": 0, "freelancers": 0, "bids": 0}
    seen_employers, seen_freelancers = set(), set()
    db = sqlite3.connect(Path(database).resolve().as_uri() + "?mode=rw", uri=True)

    def encode(value):
        return json.dumps(value, ensure_ascii=False)

    def record():
        return db.execute("INSERT INTO records DEFAULT VALUES").lastrowid

    def person(table, role, data, observed):
        url = profile_url(data["url"], role)
        rid = record()
        db.execute(
            f"INSERT INTO {table}(record_id,url,name,observed_at) VALUES(?,?,?,?)",
            (rid, url, data.get("name"), observed),
        )
        (seen_employers if table == "employers" else seen_freelancers).add(rid)
        return rid

    try:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            receipt = SaveReceipt(db, acquisition_id, "project", projects)
            if receipt.found:
                return receipt.result
            migrate_project_categories(db)
            for project in projects:
                if "category_id" in project:
                    raise ValueError("Use category_ids instead of category_id")
                project = dict(project)
                if "category_ids" not in project:
                    source, categories = known_project_categories(db, project["project_id"])
                    if categories:
                        project.update(category_ids=categories, categories_from_record_id=source)
                    else:
                        project["categories_status"] = "unknown"
                pid = project["project_id"]
                if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
                    raise ValueError("Invalid project ID")
                observed = project["observed_at"]
                project_record_id = record()
                summary = {key: value for key, value in project["bids"].items() if key != "items"}
                attachment = project.get("attachment")
                db.execute(
                    "INSERT INTO projects(record_id,url,project_id,title,description,budget,observed_at,bids_summary_json,data_json,attachment) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        project_record_id,
                        project["url"],
                        pid,
                        project.get("title"),
                        project.get("description"),
                        project.get("budget"),
                        observed,
                        encode(summary),
                        encode(project),
                        encode(attachment_snapshot(attachment)) if attachment is not None else None,
                    ),
                )
                if "category_ids" in project:
                    save_project_categories(db, project_record_id, project["category_ids"])
                for employer in project.get("employers", project.get("customers", [])):
                    cid = person("employers", "employer", employer, observed)
                    db.execute(
                        "INSERT INTO project_employers(record_id,project_id,project_record_id,employer_id) VALUES(?,?,?,?)",
                        (record(), pid, project_record_id, cid),
                    )
                for bid in project["bids"].get("items", []):
                    bid_id = bid["bid_id"]
                    if not isinstance(bid_id, int) or isinstance(bid_id, bool) or bid_id <= 0:
                        raise ValueError("Invalid bid ID")
                    fid = person("freelancers", "freelancer", bid["author"], observed)
                    rid = record()
                    values = {
                        "record_id": rid,
                        "bid_id": bid_id,
                        "project_id": pid,
                        "project_record_id": project_record_id,
                        "freelancer_id": fid,
                        **{
                            key: bid.get(key)
                            for key in (
                                "url",
                                "amount",
                                "budget_text",
                                "days",
                                "duration_text",
                                "published_at",
                                "text",
                                "rating",
                                "has_plus",
                                "positive_reviews",
                                "negative_reviews",
                                "public_text",
                            )
                        },
                        "links_json": encode(bid.get("links")),
                        "author_statistics_json": encode(bid.get("author_statistics", [])),
                        "observed_at": observed,
                        "data_json": encode(bid),
                    }
                    names = list(values)
                    db.execute(
                        f"INSERT INTO bids ({','.join(names)}) VALUES ({','.join('?' for _ in names)})",
                        list(values.values()),
                    )
                    counts["bids"] += 1
                save_work_links(
                    db,
                    project.get("showcase", []),
                    observed_at=observed,
                    project_record_id=project_record_id,
                )
                if attachment is not None:
                    if attachment.get("kind") != "project_files":
                        raise ValueError("Expected project attachments")
                    save_files(
                        attachment, root=root, connection=db, project_record_id=project_record_id
                    )
                counts["projects"] += 1
            counts["employers"], counts["freelancers"] = len(seen_employers), len(seen_freelancers)
            receipt.save(counts)
        return counts
    finally:
        db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--database", type=Path, default=DATABASE)
    args = parser.parse_args()
    payload = json.loads(args.input.read_text(encoding="utf-8"))
    print(json.dumps(save_project(payload["projects"], args.database)))
