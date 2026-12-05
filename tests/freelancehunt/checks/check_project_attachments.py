import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from functools import partial
from contextlib import closing
from unittest.mock import patch
from bs4 import BeautifulSoup
from fl_curiosity.freelancehunt.shot import shot_project
from fl_curiosity.freelancehunt.parsing.project import parse_project_files
from fl_curiosity.freelancehunt.internals.files import download_files
from fl_curiosity.freelancehunt.legacy.save_project import save_project
from fl_curiosity.tests.paths import FREELANCEHUNT_FIXTURES, REPO_ROOT

ROOT = REPO_ROOT / "freelancehunt" / "legacy"


def check_project_attachments():
    raw = json.loads(
        (FREELANCEHUNT_FIXTURES / "data/project-category-raw.json").read_text(encoding="utf-8")
    )
    source = json.loads(
        (FREELANCEHUNT_FIXTURES / "data/project_files-data.json").read_text(encoding="utf-8")
    )
    source["files"].append(
        {
            "url": "https://content.freelancehunt.com/project/cd1d4bb9-718b-492b-86a6-da11b2a83282/736239/IMG_2150.MOV",
            "name": "IMG_2150.MOV",
        }
    )
    soup = BeautifulSoup(raw["html"], "html.parser")
    for asset in source["files"]:
        link = soup.new_tag("a", href=asset["url"])
        link.string = asset["name"]
        soup.select_one("main").append(link)
    raw = {**raw, "html": str(soup)}
    assets = parse_project_files(raw)["files"]
    assert {a["url"] for a in source["files"]} <= {a["url"] for a in assets}
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        database = root / "test.sqlite"
        with closing(sqlite3.connect(database)) as db, db:
            db.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
            db.execute("INSERT INTO category_groups(group_id,name) VALUES(8,'test')")
            db.execute("INSERT INTO categories(category_id,name,group_id) VALUES(192,'video',8)")
        fetches, reads = [], []

        def fetch(url, **options):
            fetches.append(url)
            return raw

        def file(asset, limit):
            reads.append(asset["url"])
            return {
                "status": 200,
                "headers": {"content-type": "application/pdf", "content-length": "14"},
                "body": b"%PDF-test-data",
                "method": "page_response",
            }

        fetch.file = file
        with patch(
            "fl_curiosity.freelancehunt.shot.download_files",
            partial(download_files, root=root),
        ):
            project = shot_project(raw["url"], fetch=fetch)
        assert fetches == [raw["url"]] and reads == [a["url"] for a in assets]
        assert all(item["status"] == "downloaded" for item in project["attachment"]["downloads"])
        project["category_ids"] = [192]
        save_project([project], database, root=root)
        with closing(sqlite3.connect(database)) as db, db:
            assert db.execute("SELECT count(*) FROM projects").fetchone()[0] == 1
            rid, attachment = db.execute("SELECT record_id,attachment FROM projects").fetchone()
            packed = json.loads(attachment)
            assert len(packed["files"]) == len(assets)
            assert db.execute("SELECT project_record_id FROM file_collections").fetchall() == [
                (rid,)
            ]
            assert db.execute("SELECT count(*) FROM downloaded_files").fetchone()[0] == len(assets)
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
            before = db.execute("SELECT count(*) FROM records").fetchone()[0]
        (root / project["attachment"]["downloads"][0]["local_path"]).write_bytes(b"changed")
        try:
            save_project([project], database, root=root)
        except ValueError:
            pass
        else:
            raise AssertionError("Modified attachment accepted")
        with closing(sqlite3.connect(database)) as db, db:
            assert db.execute("SELECT count(*) FROM records").fetchone()[0] == before
            assert db.execute("SELECT count(*) FROM projects").fetchone()[0] == 1
        fetch.file = lambda asset, limit: None
        with patch(
            "fl_curiosity.freelancehunt.shot.download_files",
            partial(download_files, root=root),
        ):
            failed = shot_project(raw["url"], fetch=fetch)
        assert not failed["attachment"]["complete"]
        assert all(item["status"] == "error" for item in failed["attachment"]["downloads"])
        failed["category_ids"] = [192]
        save_project([failed], database, root=root)
        soup = BeautifulSoup(raw["html"], "html.parser")
        for a in soup.select("a[href]"):
            if a["href"] in {asset["url"] for asset in assets}:
                a.decompose()
        empty = {**raw, "html": str(soup), "load": {"complete": True}}

        def no_files(url, **options):
            return empty

        no_files.file = lambda *args: (_ for _ in ()).throw(
            AssertionError("No files should be downloaded")
        )
        with patch(
            "fl_curiosity.freelancehunt.shot.download_files",
            partial(download_files, root=root),
        ):
            result = shot_project(raw["url"], fetch=no_files)
        assert result["attachment"]["downloads"] == [] and result["attachment"]["complete"]
        result["category_ids"] = [192]
        save_project([result], database, root=root)
        with closing(sqlite3.connect(database)) as db, db:
            assert db.execute("SELECT count(*) FROM projects").fetchone()[0] == 3
            assert db.execute("SELECT count(*) FROM file_collections").fetchone()[0] == 3
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
    print(
        "PASS: real project fixture plus saved attachment URLs, one fetch, file bytes/paths/hash, same project record, atomic rollback, failed and empty attachments"
    )


if __name__ == "__main__":
    check_project_attachments()
