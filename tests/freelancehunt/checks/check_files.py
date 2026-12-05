import sys
from pathlib import Path

import json
import sqlite3
import tempfile
from fl_curiosity.freelancehunt.internals.files import download_files, readable
from fl_curiosity.freelancehunt.legacy.save_files import prepare_database, save_files
from fl_curiosity.freelancehunt.shot import shot_showcase
from fl_curiosity.freelancehunt.shot import shot_project
from fl_curiosity.tests.paths import REPO_ROOT


def check_files():
    for handler in (shot_showcase, shot_project):
        for invalid in (
            None,
            123,
            "https://evil.test/project/test/1.html",
            "http://freelancehunt.com/project/test/1.html",
        ):
            try:
                handler(
                    invalid,
                    fetch=lambda _: (_ for _ in ()).throw(
                        AssertionError("Network before validation")
                    ),
                )
            except ValueError:
                pass
            else:
                raise AssertionError("Invalid URL accepted")
    assert readable("../CON") != "../CON"
    assert readable("NUL") == "file"
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        database = root / "test.sqlite"
        db = sqlite3.connect(database)
        db.executescript(
            (REPO_ROOT / "freelancehunt" / "legacy" / "schema.sql").read_text(encoding="utf-8")
        )
        db.close()
        prepare_database(database)
        source = {
            "kind": "showcase",
            "source_url": "https://freelancehunt.com/ua/showcase/work/test/123.html",
            "source_id": 123,
            "title": "Readable work",
            "description": "Description",
            "freelancer": {
                "url": "https://freelancehunt.com/ua/freelancer/test.html",
                "name": "Test",
            },
            "employer": None,
            "project_id": None,
            "bid_id": None,
            "observed_at": "2026-10-09T10:00:00Z",
            "complete": True,
            "access": "public",
            "native_json": [],
            "references": [],
            "files": [
                {
                    "url": "https://content.freelancehunt.com/snippet/test/123/random.png",
                    "name": "Readable image",
                    "role": "original",
                }
            ],
        }
        request = FakeReader()
        first = download_files(source, read_file=request, root=root)
        assert first["complete"] and first["downloads"][0]["filename"] == "Readable image.png"
        assert Path(first["downloads"][0]["local_path"]).parts[:2] == ("downloads", "freelancehunt")
        a = save_files(first, database=database, root=root)
        b = save_files(first, database=database, root=root)
        assert a != b
        db = sqlite3.connect(database)
        assert db.execute("SELECT COUNT(*) FROM showcase").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM downloaded_files").fetchone()[0] == 2
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
        initial = db.execute("SELECT COUNT(*) FROM records").fetchone()[0]
        repeated = download_files(source, read_file=request, root=root)
        assert repeated["downloads"][0]["local_path"] == first["downloads"][0]["local_path"]
        request.body = b"new-content"
        second = download_files(source, read_file=request, root=root)
        assert second["downloads"][0]["filename"] == "Readable image.png"
        assert (root / first["downloads"][0]["local_path"]).read_bytes() == b"new-content"
        request.mime = "text/html"
        blocked = download_files(source, read_file=request, root=root)
        assert not blocked["complete"] and blocked["downloads"][0]["local_path"] is None
        assert (root / first["downloads"][0]["local_path"]).read_bytes() == b"new-content"
        request.mime = "image/png"
        limited = download_files(source, read_file=request, root=root, max_bytes=1)
        assert not limited["complete"]
        request.redirect = "https://evil.test/file.png"
        redirected = download_files(source, read_file=request, root=root)
        assert not redirected["complete"]
        request.redirect = None
        (root / first["downloads"][0]["local_path"]).write_bytes(b"changed")
        try:
            save_files(first, database=database, root=root)
        except ValueError:
            pass
        else:
            raise AssertionError("Modified file accepted")
        assert db.execute("SELECT COUNT(*) FROM records").fetchone()[0] == initial
        db.close()
    print(
        "PASS: URL validation, filenames, atomic replacement, failed-download preservation, HTML/size/redirect rejection, history, FK, rollback"
    )


class FakeReader:
    body = b"image-content"
    mime = "image/png"
    redirect = None

    def __call__(self, asset, limit):
        return {
            "body": self.body,
            "headers": {"content-type": self.mime, "content-length": str(len(self.body))},
            "status": 302 if self.redirect else 200,
            "method": "page_response",
        }


if __name__ == "__main__":
    check_files()
