import json
import sqlite3
import re
import sys
import tempfile
from contextlib import contextmanager, closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from fl_curiosity.freelancehunt.legacy.save_files import prepare_database, save_files
from fl_curiosity.freelancehunt.legacy.save_project import save_project
from fl_curiosity.freelancehunt.parsing.project import parse_project
from fl_curiosity.freelancehunt.parsing.project import parse_project_files
from fl_curiosity.freelancehunt.internals.pool import make_fetch, shots
from fl_curiosity.freelancehunt.legacy.runs_main import main, group_categories, checkpoint
from fl_curiosity.tests.paths import FREELANCEHUNT_FIXTURES, REPO_ROOT

ROOT = REPO_ROOT / "freelancehunt" / "legacy"


def check_attachments():
    raw = json.loads(
        (FREELANCEHUNT_FIXTURES / "data/project-category-raw.json").read_text(encoding="utf-8")
    )
    project = dict(parse_project(raw), category_ids=[192])
    assert "showcase" not in project
    assert all("links" not in bid and bid["text_html"] for bid in project["bids"]["items"])
    files = parse_project_files(raw)
    bid_id = project["bids"]["items"][0]["bid_id"]
    files.update(files=[], downloads=[], complete=True)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        dbpath = root / "freelancehunt.sqlite"
        old_schema = (ROOT / "schema.sql").read_text(encoding="utf-8")
        old_schema = re.sub(
            r",\s*attachment TEXT CHECK\(attachment IS NULL OR json_valid\(attachment\)\)",
            "",
            old_schema,
        )
        start = old_schema.index("CREATE TABLE IF NOT EXISTS showcase (")
        end = old_schema.index(";", start) + 1
        old_schema = old_schema[:start] + """CREATE TABLE IF NOT EXISTS showcase (
            record_id INTEGER PRIMARY KEY REFERENCES records(id),
            collection_record_id INTEGER NOT NULL UNIQUE REFERENCES file_collections(record_id),
            source_work_id INTEGER NOT NULL,
            freelancer_record_id INTEGER NOT NULL REFERENCES freelancers(record_id),
            title TEXT NOT NULL, description TEXT, source_url TEXT NOT NULL,
            observed_at TEXT NOT NULL, native_json TEXT NOT NULL);""" + old_schema[end:]
        with closing(sqlite3.connect(dbpath)) as db:
            db.executescript(old_schema)
            db.execute("INSERT INTO category_groups(group_id,name) VALUES(8,'test')")
            db.execute("INSERT INTO categories(category_id,name,group_id) VALUES(192,'video',8)")
            db.execute("CREATE TABLE llm_field_revisions(revision_id INTEGER PRIMARY KEY)")
            db.execute(
                "CREATE TABLE llm_field_evidence(revision_id INTEGER REFERENCES llm_field_revisions(revision_id))"
            )
            for table in ("categories", "category_groups"):
                db.execute(
                    f"ALTER TABLE {table} ADD COLUMN llm_revision_id INTEGER REFERENCES llm_field_revisions(revision_id)"
                )
            db.commit()
        prepare_database(dbpath)
        prepare_database(dbpath)
        with closing(sqlite3.connect(dbpath)) as db:
            assert not db.execute(
                "SELECT name FROM sqlite_master WHERE name LIKE 'llm_field_%'"
            ).fetchall()
            assert "llm_context" in {row[1] for row in db.execute("PRAGMA table_info(categories)")}
            assert "llm_revision_id" not in {
                row[1] for row in db.execute("PRAGMA table_info(categories)")
            }
        save_project([project], database=dbpath)
        with closing(sqlite3.connect(dbpath)) as db:
            baseline = {
                table: db.execute(f"SELECT * FROM {table} ORDER BY record_id").fetchall()
                for table in ("projects", "bids", "showcase")
            }
            columns = {
                table: [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
                for table in baseline
            }
        for data in (files, files):
            save_files(data, database=dbpath, root=root)
        with closing(sqlite3.connect(dbpath)) as db:
            for table, rows in baseline.items():
                for row in rows:
                    rid = row[columns[table].index("record_id")]
                    assert (
                        db.execute(f"SELECT * FROM {table} WHERE record_id=?", (rid,)).fetchone()
                        == row
                    )
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            latest = db.execute("SELECT max(record_id) FROM projects").fetchone()[0]
            assert db.execute(
                "SELECT category_id FROM project_categories WHERE project_record_id=?", (latest,)
            ).fetchall() == [(192,)]
            for table in ("projects",):
                attachment = json.loads(
                    db.execute(
                        f"SELECT attachment FROM {table} ORDER BY record_id DESC LIMIT 1"
                    ).fetchone()[0]
                )
                assert attachment["complete"] and attachment["files"] == []
            assert db.execute("SELECT COUNT(*) FROM showcase").fetchone()[0] == 0
            stored = db.execute(
                "SELECT text,data_json,links_json FROM bids ORDER BY record_id LIMIT 1"
            ).fetchone()
            assert stored[0] == project["bids"]["items"][0]["text"]
            assert json.loads(stored[1])["text_html"] == project["bids"]["items"][0]["text_html"]
            assert json.loads(stored[2]) is None
        with closing(sqlite3.connect(dbpath)) as db:
            db.execute("INSERT INTO categories(category_id,name,group_id) VALUES(113,'edit',8)")
            db.execute("INSERT INTO category_groups(group_id,name) VALUES(1,'other')")
            db.execute("INSERT INTO categories(category_id,name,group_id) VALUES(999,'other',1)")
            db.commit()
        assert group_categories(dbpath, 8) == [113, 192]
        with (
            patch(
                "pathlib.Path.replace", side_effect=[PermissionError("sharing violation"), None]
            ) as replace,
            patch("fl_curiosity.freelancehunt.legacy.runs_main.time.sleep"),
        ):
            checkpoint(root / "locked.json", {"test": True})
            assert replace.call_count == 2
        calls = []

        @contextmanager
        def session(**options):
            assert options["profile_id"] == 0

            def collect(categories):
                calls.append(categories)
                return [{"url": raw["url"], "category_ids": [113, 192]}]

            yield collect

        output = root / "run.json"
        with patch("fl_curiosity.freelancehunt.legacy.runs_main.shot_session", session):
            result = main(database=dbpath, output=output)
        assert (
            calls == [[113, 192]]
            and result["complete"]
            and result["projects"] == [{"url": raw["url"], "category_ids": [113, 192]}]
            and result["saved_projects"] == 1
        )
        assert json.loads(output.read_text(encoding="utf-8")) == result
        with closing(sqlite3.connect(dbpath)) as db:
            assert db.execute(
                "SELECT category_id FROM project_categories WHERE project_record_id=(SELECT max(record_id) FROM projects) ORDER BY category_id"
            ).fetchall() == [(113,), (192,)]
            db.execute("UPDATE categories SET group_id=1")
            db.commit()
        with patch(
            "fl_curiosity.freelancehunt.legacy.runs_main.shot_session",
            side_effect=AssertionError("Unexpected browser"),
        ):
            try:
                main(database=dbpath, output=output)
            except ValueError:
                pass
            else:
                raise AssertionError("Empty group accepted")
    page = SimpleNamespace(url=raw["url"])

    def opener(url):
        return page

    opener.page = page
    with patch(
        "fl_curiosity.freelancehunt.internals.pool.fetch_page", return_value=raw
    ) as fetch_page:
        fetch = make_fetch(opener, reuse=True, pause=lambda _: None)
        fetch(raw["url"])
        fetch(raw["url"].replace("/ua/project/", "/project/"))
        assert fetch_page.call_count == 1
        page.url = "https://freelancehunt.com/ua/"
        fetch(raw["url"])
        assert fetch_page.call_count == 2
    fake = lambda url, **options: raw
    fake.file = lambda *args: (_ for _ in ()).throw(AssertionError("Unexpected file request"))
    print(
        "PASS: real project/bid/work fixture, migration, immutable observations, attachment states, group-8 main dispatch, JSON output, empty group rejection, page reuse"
    )


if __name__ == "__main__":
    check_attachments()
