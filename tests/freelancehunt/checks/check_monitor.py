import sys
import json
import sqlite3
import tempfile
import threading
from pathlib import Path
from contextlib import contextmanager
from unittest.mock import patch
from fl_curiosity.freelancehunt.legacy import runs_main as main
from fl_curiosity.freelancehunt.internals.pool import shot_pool
from fl_curiosity.freelancehunt.legacy.save_employer import save_employer
from fl_curiosity.tests.paths import REPO_ROOT


def check_pool():
    opened, closed, assigned = {}, {}, []

    @contextmanager
    def session(*, profile_id, headless=False):
        owner = threading.get_ident()
        opened[profile_id] = owner

        def collect(target, **options):
            assert threading.get_ident() == owner
            assigned.append((profile_id, target, options))
            if target == "bad":
                raise ValueError("controlled")
            return target

        try:
            yield collect
        finally:
            closed[profile_id] = threading.get_ident()

    with (
        patch("fl_curiosity.freelancehunt.internals.pool.select_profile"),
        patch("fl_curiosity.freelancehunt.internals.pool.shot_session", side_effect=session),
    ):
        with shot_pool(profile_ids=tuple(range(10))) as run:
            assert (
                len(list(run([{"kind": "freelancer", "target": str(i)} for i in range(10)]))) == 10
            )
            events = list(
                run([{"kind": "employer", "target": "bad"}, {"kind": "showcase", "target": "work"}])
            )
            assert sum("error" in e for e in events) == 1
            assert list(run([{"kind": "projects", "target": [192]}]))[0]["data"] == [192]
    assert len(opened) == 10 and opened == closed and len(set(opened.values())) == 10
    assert next(n for n, t, o in assigned if t == "bad") == 0
    assert next(n for n, t, o in assigned if t == "work") == 1
    assert assigned[-1][2] == {"first_page_only": True}


def check_storage():
    with tempfile.TemporaryDirectory() as tmp:
        dbpath = Path(tmp) / "freelancehunt.sqlite"
        db = sqlite3.connect(dbpath)
        schema = REPO_ROOT / "freelancehunt" / "legacy" / "schema.sql"
        db.executescript(schema.read_text(encoding="utf-8"))
        rid = db.execute("INSERT INTO records DEFAULT VALUES").lastrowid
        db.execute(
            "INSERT INTO employers(record_id,url,name,observed_at) VALUES(?,?,?,?)",
            (rid, "https://freelancehunt.com/ua/employer/test.html", "Test", "now"),
        )
        db.commit()
        assert len(main.pending_entities(dbpath, "employer")) == 1
        pid = db.execute("INSERT INTO records DEFAULT VALUES").lastrowid
        db.execute(
            "INSERT INTO projects(record_id,project_id,url) VALUES(?,?,?)",
            (pid, 1, "https://freelancehunt.com/project/test/1.html"),
        )
        link = db.execute("INSERT INTO records DEFAULT VALUES").lastrowid
        db.execute(
            "INSERT INTO project_employers(record_id,project_id,project_record_id,employer_id) VALUES(?,?,?,?)",
            (link, 1, pid, rid),
        )
        db.commit()
        assert len(main.pending_entities(dbpath, "employer", project_ids=[1])) == 1
        assert main.pending_entities(dbpath, "employer", project_ids=[2]) == []
        assert main.pending_entities(dbpath, "employer", project_ids=[]) == []
        data = {
            "url": "https://freelancehunt.com/employer/test.html",
            "name": "Test",
            "observed_at": "now",
            "profile_id": 123,
            "reviews": {"complete": False},
        }
        save_employer(data, dbpath)
        assert main.pending_entities(dbpath, "employer") == []
        assert db.execute("SELECT count(*) FROM employers").fetchone()[0] == 2
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        db.close()


def check_cycles():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        calls = []

        @contextmanager
        def pool(**options):
            def run(jobs):
                for job in jobs:
                    calls.append(job)
                    yield {
                        "profile_id": 0,
                        "job": job,
                        "data": (
                            [
                                {
                                    "url": "https://freelancehunt.com/project/test/1.html",
                                    "category_ids": [192],
                                }
                            ]
                            if job["kind"] == "projects"
                            else {"url": job["target"]}
                        ),
                    }

            yield run

        pending = {"freelancer": True, "showcase": True, "employer": True}

        def entities(db, kind, **options):
            if pending[kind]:
                pending[kind] = False
                return [{"kind": kind, "target": kind}]
            return []

        with (
            patch.object(main, "__file__", str(root / "scripts/freelancehunt/runs/main.py")),
            patch.object(main, "available_profiles", return_value=([0], [])),
            patch.object(main, "group_categories", return_value=[192]),
            patch.object(main, "shot_pool", side_effect=pool),
            patch.object(main, "pending_entities", side_effect=entities),
            patch.object(main, "save_projects"),
            patch.object(main, "save_project"),
            patch.object(main, "save_freelancer"),
            patch.object(main, "save_showcase"),
            patch.object(main, "save_employer"),
        ):
            result = main.monitor(database=root / "unused", workers=1, interval=0, cycles=2)
        assert [j["kind"] for j in calls] == [
            "projects",
            "project",
            "freelancer",
            "showcase",
            "employer",
            "projects",
            "project",
        ]
        assert result["cycle"] == 2 and not result["running"]


if __name__ == "__main__":
    check_pool()
    check_storage()
    check_cycles()
    print(
        "PASS: persistent ten-profile pool, round robin across stages, isolated errors, append-only employers, known entities skipped, repeated cycles"
    )
