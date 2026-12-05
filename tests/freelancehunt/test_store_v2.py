"""Freelancehunt v2 results: current rows by the site's ids, journals only on change."""

from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
import tempfile
import unittest

from fl_curiosity.freelancehunt.db import core as store_v2
from fl_curiosity.freelancehunt.db.core import JOURNAL_ROWS, prepare
from fl_curiosity.freelancehunt.kinds.employer import save_employer
from fl_curiosity.freelancehunt.kinds.freelancer import save_freelancer
from fl_curiosity.freelancehunt.kinds.project import save_project
from fl_curiosity.freelancehunt.kinds.showcase import save_showcase

SITE = "https://freelancehunt.com"


def bid(bid_id, login, amount=100, statistics=None):
    return {
        "bid_id": bid_id,
        "url": f"{SITE}/project/test/1.html#bid-{bid_id}",
        "amount": amount,
        "text": f"bid {bid_id}",
        "author": {"url": f"{SITE}/freelancer/{login}.html", "name": login.title()},
        "author_statistics": statistics or [],
        "links": [],
    }


def project(observed, bids, **values):
    return {
        "project_id": 1,
        "url": f"{SITE}/project/test/1.html",
        "title": "Test",
        "description": "Text",
        "budget": "1000 UAH",
        "observed_at": observed,
        "category_ids": [5],
        "employers": [{"url": f"{SITE}/employer/boss.html", "name": "Boss"}],
        "bids": {"advertised_count": len(bids), "items": bids},
        **values,
    }


def person(role, login, observed, **values):
    data = {
        "url": f"{SITE}/{role}/{login}.html",
        "name": login.title(),
        "observed_at": observed,
        "profile_id": 77,
        **values,
    }
    if role == "freelancer":
        data.setdefault("portfolio", {"items": [{"work_id": 9, "title": "Work"}]})
    return data


class StoreV2Test(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = self.root / "freelancehunt-v2.sqlite"
        prepare(self.database)

    def query(self, sql, *args):
        with closing(sqlite3.connect(self.database)) as db:
            return db.execute(sql, args).fetchall()

    def test_new_database_is_v2_and_other_databases_are_refused(self):
        self.assertEqual(self.query("PRAGMA user_version"), [(2,)])
        prepare(self.database)
        old = self.root / "v1.sqlite"
        with closing(sqlite3.connect(old)) as db:
            db.execute("CREATE TABLE records(id INTEGER PRIMARY KEY)")
        with self.assertRaisesRegex(ValueError, "not a Freelancehunt v2"):
            prepare(old)
        with self.assertRaisesRegex(ValueError, "not a Freelancehunt v2"):
            save_project([project("t1", [])], old)
        self.assertEqual(self.query("SELECT name FROM sqlite_master WHERE name='records'"), [])

    def test_unchanged_project_moves_last_seen_and_changed_bid_adds_one_snapshot(self):
        save_project(
            [project("2026-12-04T10:00:00Z", [bid(11, "ann"), bid(12, "bob")])], self.database
        )
        before = self.query(JOURNAL_ROWS)[0][0]
        # Same content, later time and another bid order: no new journal rows.
        save_project(
            [project("2026-12-04T10:15:00Z", [bid(12, "bob"), bid(11, "ann")])], self.database
        )
        self.assertEqual(self.query(JOURNAL_ROWS)[0][0], before)
        self.assertEqual(
            self.query("SELECT observed_at,last_seen_at FROM project_snapshots WHERE project_id=1"),
            [("2026-12-04T10:00:00Z", "2026-12-04T10:15:00Z")],
        )
        save_project(
            [project("2026-12-04T10:30:00Z", [bid(11, "ann", amount=90), bid(12, "bob")])],
            self.database,
        )
        self.assertEqual(
            self.query("SELECT bid_id,count(*) FROM bid_snapshots GROUP BY bid_id ORDER BY bid_id"),
            [(11, 2), (12, 1)],
        )
        self.assertEqual(self.query("SELECT count(*) FROM project_snapshots"), [(1,)])
        self.assertEqual(
            self.query(
                "SELECT amount,project_id,freelancer_login,last_seen_at FROM bids WHERE bid_id=11"
            ),
            [(90, 1, "ann", "2026-12-04T10:30:00Z")],
        )
        self.assertEqual(self.query("SELECT category_id FROM project_categories"), [(5,)])
        self.assertEqual(self.query("SELECT employer_login FROM project_employers"), [("boss",)])

    def test_an_older_replay_does_not_overwrite_the_current_row(self):
        save_project([project("t2", [bid(11, "ann", amount=90)])], self.database)
        save_project([project("t1", [bid(11, "ann", amount=50)])], self.database)
        self.assertEqual(self.query("SELECT amount,observed_at FROM bids"), [(90, "t2")])

    def test_bid_authors_are_links_until_their_profile_is_saved(self):
        for observed in ("t1", "t2", "t3"):
            save_project([project(observed, [bid(11, "ann")])], self.database)
        self.assertEqual(
            self.query("SELECT login,data_json,first_seen_at,last_seen_at FROM freelancers"),
            [("ann", None, "t1", "t3")],
        )
        self.assertEqual(self.query("SELECT count(*) FROM freelancer_snapshots"), [(0,)])
        save_freelancer(person("freelancer", "ann", "t4"), self.database)
        save_freelancer(person("freelancer", "ann", "t5"), self.database)
        save_project([project("t6", [bid(11, "ann")])], self.database)
        self.assertEqual(
            self.query("SELECT profile_id,observed_at,last_seen_at FROM freelancers"),
            [(77, "t5", "t6")],
        )
        self.assertEqual(
            self.query("SELECT observed_at,last_seen_at FROM freelancer_snapshots"), [("t4", "t5")]
        )
        self.assertEqual(
            self.query("SELECT work_id,freelancer_login,title FROM works"), [(9, "ann", "Work")]
        )

    def test_profile_id_under_a_new_login_moves_references(self):
        save_project([project("t1", [])], self.database)
        save_employer(person("employer", "boss", "t2"), self.database)
        save_employer(person("employer", "chief", "t3", name="Boss"), self.database)
        self.assertEqual(self.query("SELECT login,profile_id FROM employers"), [("chief", 77)])
        self.assertEqual(self.query("SELECT employer_login FROM project_employers"), [("chief",)])
        self.assertEqual(
            self.query("SELECT login,observed_at FROM employer_snapshots ORDER BY observed_at"),
            [("chief", "t2"), ("chief", "t3")],
        )
        self.assertEqual(
            self.query("SELECT role,profile_id,old_login,new_login FROM login_changes"),
            [("employer", 77, "boss", "chief")],
        )

    def test_files_are_kept_by_content_and_failed_urls_have_no_hash(self):
        downloads = self.root / "files" / "downloads"
        downloads.mkdir(parents=True)
        content = b"same bytes"
        (downloads / "a.bin").write_bytes(content)
        digest = sha256(content).hexdigest()

        def item(url, **values):
            return {
                "url": url,
                "role": "file",
                "status": "downloaded",
                "local_path": "downloads/a.bin",
                "bytes": len(content),
                "sha256": digest,
                **values,
            }

        work = {
            "kind": "showcase",
            "source_id": 9,
            "source_url": f"{SITE}/showcase/9.html",
            "title": "Work",
            "native_json": {},
            "freelancer": {"url": f"{SITE}/freelancer/ann.html", "name": "Ann"},
            "observed_at": "t1",
            "complete": False,
            "access": "public",
            "references": [],
            "downloads": [
                item("https://cdn.example/a.bin"),
                item("https://cdn.example/b.bin"),
                {
                    "url": "https://cdn.example/c.bin",
                    "role": "file",
                    "status": "error",
                    "http_status": 404,
                    "error": "not found",
                },
            ],
        }
        save_showcase(work, database=self.database, root=self.root / "files")
        save_showcase(
            {**work, "observed_at": "t2"}, database=self.database, root=self.root / "files"
        )
        self.assertEqual(
            self.query("SELECT sha256,size_bytes FROM files"), [(digest, len(content))]
        )
        self.assertEqual(
            self.query("SELECT url,sha256,status,last_seen_at FROM file_urls ORDER BY url"),
            [
                ("https://cdn.example/a.bin", digest, "downloaded", "t2"),
                ("https://cdn.example/b.bin", digest, "downloaded", "t2"),
                ("https://cdn.example/c.bin", None, "error", "t2"),
            ],
        )
        self.assertEqual(self.query("SELECT count(*) FROM attachments WHERE owner_key='9'"), [(3,)])
        self.assertEqual(self.query("SELECT count(*) FROM work_snapshots"), [(1,)])

    def test_a_replayed_acquisition_writes_nothing_twice(self):
        data = [project("t1", [bid(11, "ann")])]
        first = save_project(data, self.database, acquisition_id="watch:1")
        rows = self.query(JOURNAL_ROWS)
        self.assertEqual(save_project(data, self.database, acquisition_id="watch:1"), first)
        self.assertEqual(self.query(JOURNAL_ROWS), rows)

    def test_hash_ignores_observation_times_only(self):
        a = {"observed_at": "t1", "attachment": {"observed_at": "t1", "files": [1]}}
        b = {"observed_at": "t2", "attachment": {"observed_at": "t2", "files": [1]}}
        self.assertEqual(store_v2.content_hash(a), store_v2.content_hash(b))
        b["attachment"]["files"] = [2]
        self.assertNotEqual(store_v2.content_hash(a), store_v2.content_hash(b))


if __name__ == "__main__":
    unittest.main()
