import json
import sqlite3
import urllib.request
from pathlib import Path

from ..paths import FREELANCEHUNT_DATA

ROOT = Path(__file__).resolve().parent
SOURCE = "https://api.freelancehunt.com/v2/skills"


def collect_categories(*, database=None, fetch=None):
    from ..network import get
    from .save_files import DATABASE, prepare_database

    database = Path(database or DATABASE)
    database.parent.mkdir(parents=True, exist_ok=True)
    if not database.exists():
        database.touch()
    prepare_database(database)
    if fetch is None:
        response = get(SOURCE, domains=("api.freelancehunt.com",))
        response.raise_for_status()
        payload = response.json()
    else:
        payload = fetch(SOURCE)
    groups, categories = parse_categories(payload)
    output = FREELANCEHUNT_DATA / "skills-response.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return save_categories(groups, categories, database)


def parse_categories(payload):
    if payload.get("links", {}).get("next"):
        raise ValueError("Справочник имеет следующую страницу; неполный снимок не сохраняется")
    groups, categories = {}, {}
    for item in payload["data"]:
        category_id = item["id"]
        attributes = item["attributes"]
        group = attributes["group"]
        if item["type"] != "skill" or any(
            type(value) is not int or value <= 0 for value in (category_id, group["id"])
        ):
            raise ValueError("Неверный тип сущности или ID")
        if any(
            not isinstance(value, str) or not value.strip()
            for value in (attributes["name"], group["name"])
        ):
            raise ValueError("Пустое название")
        if category_id in categories:
            raise ValueError("Повторный ID категории в ответе")
        if group["id"] in groups and groups[group["id"]] != group["name"]:
            raise ValueError("Противоречивые названия группы")
        groups[group["id"]] = group["name"]
        categories[category_id] = {"name": attributes["name"], "group_id": group["id"]}
    if not categories:
        raise ValueError("Пустой справочник")
    return groups, categories


def save_categories(groups, categories, database=FREELANCEHUNT_DATA / "freelancehunt.sqlite"):
    connection = sqlite3.connect(Path(database).resolve().as_uri() + "?mode=rw", uri=True)
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            stored_groups = dict(connection.execute("SELECT group_id,name FROM category_groups"))
            stored_categories = {
                row[0]: {"name": row[1], "group_id": row[2]}
                for row in connection.execute("SELECT category_id,name,group_id FROM categories")
            }
            if stored_groups or stored_categories:
                if stored_groups != groups or stored_categories != categories:
                    raise ValueError(
                        "Справочник отличается от сайта: изменения нужно рассмотреть вручную при разработке"
                    )
                return {
                    "categories": len(categories),
                    "groups": len(groups),
                    "changed": False,
                    "source": SOURCE,
                }
            connection.executemany(
                "INSERT INTO category_groups(group_id,name) VALUES (?,?)", sorted(groups.items())
            )
            connection.executemany(
                "INSERT INTO categories(category_id,name,group_id) VALUES (?,?,?)",
                [(key, item["name"], item["group_id"]) for key, item in sorted(categories.items())],
            )
        return {
            "categories": len(categories),
            "groups": len(groups),
            "changed": True,
            "source": SOURCE,
        }
    finally:
        connection.close()


if __name__ == "__main__":
    print(json.dumps(collect_categories(), ensure_ascii=False, indent=2))
