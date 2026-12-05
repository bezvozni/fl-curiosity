import json
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from fl_curiosity.freelancehunt.legacy.collect_categories import (
    ROOT,
    parse_categories,
    save_categories,
)
from fl_curiosity.freelancehunt.legacy.collect_projects import parse_projects
from fl_curiosity.freelancehunt.legacy.save_projects import save_projects
from fl_curiosity.freelancehunt.legacy.save_project import save_project
from fl_curiosity.freelancehunt.legacy.save_files import prepare_database
from fl_curiosity.freelancehunt.legacy.project_categories import (
    migrate_project_categories,
    known_project_categories,
)
from fl_curiosity.freelancehunt.parsing.project import parse_project
from fl_curiosity.tests.paths import FREELANCEHUNT_FIXTURES


def check_project_category():
    for html in (
        '<h1>Projects</h1><article class="project-card"><a class="project-link" href="/project/test/1.html">P</a></article>',
        '<h1>Projects</h1><a class="project-link" href="/project/test/1.html">P</a>',
    ):
        try:
            parse_projects(html, "https://freelancehunt.com/ua/projects")
        except RuntimeError:
            pass
        else:
            raise AssertionError("Missing card/category silently accepted")
    with tempfile.TemporaryDirectory() as temp:
        database = Path(temp) / "test.sqlite"
        database.touch()
        save_categories(
            *parse_categories(
                json.loads(
                    (FREELANCEHUNT_FIXTURES / "data/skills-response.json").read_text(
                        encoding="utf-8"
                    )
                )
            ),
            database,
        )
        url = "https://freelancehunt.com/project/test/123.html"
        item = {"url": url, "category_ids": [113, 192, 113]}
        save_projects([item], database)
        data = {
            "project_id": 123,
            "url": url,
            "observed_at": "2026-10-10T00:00:00Z",
            "bids": {"items": [], "collected_count": 0},
        }
        save_project([data], database)
        save_project([{**data, "category_ids": [192]}], database)
        with closing(sqlite3.connect(database)) as db:
            ids = [r[0] for r in db.execute("SELECT record_id FROM projects ORDER BY record_id")]
            sets = [
                [
                    r[0]
                    for r in db.execute(
                        "SELECT category_id FROM project_categories WHERE project_record_id=? ORDER BY category_id",
                        (rid,),
                    )
                ]
                for rid in ids
            ]
            assert sets == [[113, 192], [113, 192], [192]]
            assert known_project_categories(db, 123) == (ids[-1], [192])
            assert "category_id" not in {r[1] for r in db.execute("PRAGMA table_info(projects)")}
            packed = json.loads(
                db.execute(
                    "SELECT data_json FROM projects WHERE record_id=?", (ids[1],)
                ).fetchone()[0]
            )
            assert packed["categories_from_record_id"] == ids[0]
            baseline = db.execute("SELECT * FROM projects ORDER BY record_id").fetchall()
            before = db.execute("SELECT count(*) FROM records").fetchone()[0]
        for categories in ([], [True], [0], [192, 999999], None):
            for action in (
                lambda: save_projects([{**item, "category_ids": categories}], database),
                lambda: save_project([{**data, "category_ids": categories}], database),
            ):
                try:
                    action()
                except (ValueError, sqlite3.IntegrityError):
                    pass
                else:
                    raise AssertionError("Invalid categories accepted")
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("SELECT count(*) FROM records").fetchone()[0] == before
            assert db.execute("SELECT * FROM projects ORDER BY record_id").fetchall() == baseline
            db.execute(
                "ALTER TABLE projects ADD COLUMN category_id INTEGER REFERENCES categories(category_id)"
            )
            db.execute("CREATE INDEX projects_category_id ON projects(category_id)")
            rid = db.execute(
                "INSERT INTO records(created_at) VALUES ('2020-01-01T00:00:00Z')"
            ).lastrowid
            db.execute(
                "INSERT INTO projects(record_id,project_id,url,category_id) VALUES (?,?,?,?)",
                (rid, 456, url, 101),
            )
            db.execute("UPDATE projects SET category_id=192 WHERE record_id=?", (ids[0],))
            db.commit()
            relations_before = db.execute("SELECT count(*) FROM project_categories").fetchone()[0]
            rows_before = db.execute(
                "SELECT record_id,project_id,url,data_json,attachment FROM projects ORDER BY record_id"
            ).fetchall()
        prepare_database(database)
        prepare_database(database)
        with closing(sqlite3.connect(database)) as db:
            assert (
                db.execute("SELECT count(*) FROM project_categories").fetchone()[0]
                == relations_before + 1
            )
            assert (
                db.execute(
                    "SELECT record_id,project_id,url,data_json,attachment FROM projects ORDER BY record_id"
                ).fetchall()
                == rows_before
            )
            assert (
                db.execute(
                    "SELECT r.created_at FROM project_categories c JOIN records r ON r.id=c.record_id WHERE c.project_record_id=?",
                    (rid,),
                ).fetchone()[0]
                == "2020-01-01T00:00:00Z"
            )
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            db.execute("ALTER TABLE projects ADD COLUMN category_id INTEGER")
            db.execute("UPDATE projects SET category_id=999999 WHERE record_id=?", (rid,))
            db.commit()
            try:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    migrate_project_categories(db)
            except ValueError:
                pass
            else:
                raise AssertionError("Broken migration committed")
            assert "category_id" in {r[1] for r in db.execute("PRAGMA table_info(projects)")}
            assert (
                db.execute("SELECT count(*) FROM project_categories").fetchone()[0]
                == relations_before + 1
            )
            db.execute("ALTER TABLE projects DROP COLUMN category_id")
            db.commit()
        cards = FREELANCEHUNT_FIXTURES / "data/category-cards.html"
        if cards.exists():
            items = parse_projects(
                cards.read_text(encoding="utf-8"), "https://freelancehunt.com/ua/projects"
            )
            lookup = {item["url"].rsplit("/", 1)[-1]: item["category_ids"] for item in items}
            assert lookup["1657876.html"] == [113, 101] and lookup["1657908.html"] == [192]
            assert save_projects(items, database) == len(items)
            print("PASS: actual listing cards:", len(items))
        raw_path = FREELANCEHUNT_FIXTURES / "data/project-category-raw.json"
        if raw_path.exists():
            actual = parse_project(json.loads(raw_path.read_text(encoding="utf-8")))
            assert actual["bids"]["items"]
            counts = save_project([actual], database)
            assert counts["bids"] == len(actual["bids"]["items"])
        unknown = {
            **data,
            "project_id": 987654,
            "url": "https://freelancehunt.com/project/unknown/987654.html",
        }
        save_project([unknown], database)
        with closing(sqlite3.connect(database)) as db:
            row = db.execute(
                "SELECT record_id,data_json FROM projects WHERE project_id=987654"
            ).fetchone()
            assert json.loads(row[1])["categories_status"] == "unknown"
            assert not db.execute(
                "SELECT 1 FROM project_categories WHERE project_record_id=?", (row[0],)
            ).fetchone()
    print(
        "PASS: many-to-many links/details, latest set, inheritance provenance, append-only, FK rollback, idempotent legacy migration and failed migration rollback"
    )


if __name__ == "__main__":
    check_project_category()
