import json
import copy
import sqlite3
import sys
import tempfile
from pathlib import Path
from contextlib import closing
from fl_curiosity.freelancehunt.legacy.collect_categories import (
    ROOT,
    parse_categories,
    save_categories,
)
from fl_curiosity.tests.paths import FREELANCEHUNT_FIXTURES


def check_categories():
    payload = json.loads(
        (FREELANCEHUNT_FIXTURES / "data/skills-response.json").read_text(encoding="utf-8")
    )
    groups, categories = parse_categories(payload)
    assert categories[192]["name"] == "AI створення відео"
    with tempfile.TemporaryDirectory() as temporary:
        database = Path(temporary) / "freelancehunt.sqlite"
        database.touch()
        first = save_categories(groups, categories, database)
        second = save_categories(groups, categories, database)
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("SELECT count(*) FROM categories").fetchone()[0] == len(
                categories
            )
            assert connection.execute("SELECT count(*) FROM category_groups").fetchone()[0] == len(
                groups
            )
            assert first["changed"] is True and second["changed"] is False
            assert connection.execute("SELECT count(*) FROM records").fetchone()[0] == 0
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            before = connection.execute("SELECT count(*) FROM records").fetchone()[0]
        invalid = copy.deepcopy(categories)
        invalid[192]["group_id"] = -1
        try:
            save_categories(groups, invalid, database)
        except ValueError:
            pass
        else:
            raise AssertionError("Неверная связь была сохранена")
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute("SELECT count(*) FROM records").fetchone()[0] == before
    for invalid in (
        {"data": [], "links": {}},
        {**payload, "links": {"next": "https://api.freelancehunt.com/v2/skills?page=2"}},
        {**payload, "data": payload["data"] + [payload["data"][0]]},
    ):
        try:
            parse_categories(invalid)
        except ValueError:
            pass
        else:
            raise AssertionError("Неполный или противоречивый справочник принят")
    print(
        f"PASS: real response {len(categories)} categories / {len(groups)} groups; static/idempotent import, no records, FK, rollback, partial/duplicate rejection"
    )


if __name__ == "__main__":
    check_categories()
