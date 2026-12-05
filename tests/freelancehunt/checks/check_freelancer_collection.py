import sys
import copy
import sqlite3
import tempfile
from pathlib import Path
from contextlib import closing
from unittest.mock import patch
from fl_curiosity.freelancehunt.shot import shot_freelancer
from fl_curiosity.freelancehunt.parsing.freelancer import parse_freelancer
from fl_curiosity.freelancehunt.legacy.save_freelancer import save_freelancer
from fl_curiosity.tests.paths import REPO_ROOT

ROOT = REPO_ROOT / "freelancehunt" / "legacy"
URL = "https://freelancehunt.com/freelancer/test.html"
WORK = "https://freelancehunt.com/ua/showcase/work/example/123.html"


def check_collection():
    html = f'<html><main><div class="profile-details"><div class="name"><a href="{URL}">Test</a></div></div><a id="tab-portfolio">Portfolio 1</a><div id="portfolio"><div class="grid"><article class="portfolio-item" data-snippet-id="123"><header><meta itemprop="name" content="Full work title"><a href="{WORK}" data-snippet-title itemprop="url"><span itemprop="headline">Full work...</span></a></header></article></div></div></main></html>'
    parsed = parse_freelancer({"url": URL, "html": html, "responses": []})
    assert parsed["portfolio"]["linked_count"] == 1
    assert parsed["portfolio"]["items"][0]["source_url"] == WORK
    assert parsed["portfolio"]["items"][0]["title"] == "Full work title"
    data = {
        "url": URL,
        "name": "Test",
        "profile_id": 42,
        "observed_at": "2026-10-10T00:00:00+00:00",
        "portfolio": {
            "items": [
                {"work_id": 123, "title": "Example", "source_url": WORK},
                {"work_id": 456, "title": "Blocked", "source_url": None},
            ],
            "collected_count": 2,
            "linked_count": 1,
            "links_complete": False,
            "complete": True,
        },
        "reviews": {"complete": True},
    }

    def fetch(*args, **options):
        return {"url": URL}

    def no_card_open(*args, **kwargs):
        raise AssertionError("Individual work opened during profile collection")

    fetch.spec = no_card_open
    with patch(
        "fl_curiosity.freelancehunt.shot.parse_freelancer",
        return_value=copy.deepcopy(data),
    ):
        result = shot_freelancer(URL, fetch=fetch)
    assert result["portfolio"]["items"][0]["source_url"] == WORK
    assert result["portfolio"]["items"][1]["source_url"] is None
    assert result["portfolio"]["linked_count"] == 1 and not result["portfolio"]["links_complete"]
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "freelancehunt.sqlite"
        with closing(sqlite3.connect(path)) as db:
            db.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
        a = save_freelancer(result, path)
        b = save_freelancer(result, path)
        assert a != b
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT count(*) FROM freelancers").fetchone()[0] == 2
            assert db.execute("SELECT count(*) FROM showcase").fetchone()[0] == 4
            assert (
                db.execute(
                    "SELECT source_url FROM showcase WHERE freelancer_record_id=? AND source_work_id=123",
                    (a,),
                ).fetchone()[0]
                == WORK
            )
            assert (
                db.execute(
                    "SELECT source_url FROM showcase WHERE freelancer_record_id=? AND source_work_id=456",
                    (b,),
                ).fetchone()[0]
                is None
            )
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
        invalid = copy.deepcopy(result)
        invalid["portfolio"]["items"][1]["work_id"] = None
        try:
            save_freelancer(invalid, path)
        except sqlite3.IntegrityError:
            pass
        else:
            raise AssertionError("Invalid work identity accepted")
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("SELECT count(*) FROM freelancers").fetchone()[0] == 2
    print(
        "PASS: actual work URL, explicit missing link, independent observations, work ownership, transaction rollback"
    )


if __name__ == "__main__":
    check_collection()
