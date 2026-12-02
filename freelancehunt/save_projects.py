import re
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from .project_categories import save_project_categories, migrate_project_categories

from ..paths import FREELANCEHUNT_DATA

DATABASE = FREELANCEHUNT_DATA / "freelancehunt.sqlite"


def save_projects(items, database: Path = DATABASE) -> int:
    projects = {}
    for item in items:
        url = item["url"]
        categories = item["category_ids"]
        if (
            not isinstance(categories, list)
            or not categories
            or any(type(value) is not int or value <= 0 for value in categories)
        ):
            raise ValueError("Project must have positive category IDs")
        parsed = urlsplit(url)
        match = re.fullmatch(r"/(?:ua/|en/|ru/)?project/[^/]+/(\d+)\.html", parsed.path)
        if (
            parsed.scheme != "https"
            or parsed.netloc != "freelancehunt.com"
            or not match
            or int(match[1]) <= 0
        ):
            raise ValueError("Invalid Freelancehunt project URL")
        project = projects.setdefault(
            int(match[1]),
            {
                "url": urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", "")),
                "category_ids": [],
            },
        )
        project["category_ids"] = list(dict.fromkeys(project["category_ids"] + categories))

    connection = sqlite3.connect(Path(database).resolve().as_uri() + "?mode=rw", uri=True)
    added = 0
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript(
            (Path(__file__).resolve().parent / "schema.sql").read_text(encoding="utf-8")
        )
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            migrate_project_categories(connection)
            for project_id, project in projects.items():
                record_id = connection.execute("INSERT INTO records DEFAULT VALUES").lastrowid
                connection.execute(
                    "INSERT INTO projects (url, project_id, record_id) VALUES (?, ?, ?)",
                    (project["url"], project_id, record_id),
                )
                save_project_categories(connection, record_id, project["category_ids"])
                added += 1
        return added
    finally:
        connection.close()
