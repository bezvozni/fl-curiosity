"""Store(keep_bodies=...): kept bodies are compressed and read back raw, the rest are empty."""

from contextlib import closing
from hashlib import sha256
from pathlib import Path
import sqlite3
import tempfile
import unittest

from fl_curiosity.model import Page, Record, Request
from fl_curiosity.store import PACKED, Store, pack, unpack


class PackedBodies(unittest.TestCase):
    def test_pack_round_trip_and_old_rows(self):
        body = b"<html>" + b"job " * 5000 + b"</html>"
        self.assertTrue(pack(body).startswith(PACKED))
        self.assertLess(len(pack(body)), len(body) // 10)
        self.assertEqual(unpack(pack(body)), body)
        self.assertEqual(unpack(body), body)
        self.assertEqual(unpack(memoryview(pack(body))), body)
        self.assertIsNone(unpack(None))

    def test_store_writes_packed_and_reads_raw(self):
        body = b"<html>" + b"card " * 4000 + b"</html>"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "queue.sqlite"
            store = Store(path, keep_bodies={"listing"})
            run = store.start("upwork", "https://www.upwork.com/nx/search/jobs/?page=1")
            task = store.claim(run, "test")
            page = Page(
                records=[Record(id="~01", kind="job", title="T", url="https://x/~01")], followups=[]
            )
            store.finish(task, page, body)
            row = store.db.execute(
                "SELECT r.body, r.sha256 FROM responses r WHERE task_id=?", (task["id"],)
            ).fetchone()
            self.assertEqual(row["body"], body)
            self.assertEqual(row[0], body)
            raw, digest = row
            self.assertEqual(raw, body)
            self.assertEqual(digest, sha256(body).hexdigest())
            store.db.close()
            # sqlite3's context manager only commits; closing frees the file for Windows cleanup.
            with closing(sqlite3.connect(path)) as plain:
                stored = plain.execute("SELECT body FROM responses").fetchone()[0]
            self.assertTrue(stored.startswith(PACKED))
            self.assertLess(len(stored), len(body) // 10)

    def test_a_run_keeps_only_its_latest_done_listing_body(self):
        first, second = b"<html>page 1</html>", b"<html>page 2</html>"
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "queue.sqlite", keep_bodies={"listing"})
            source = "https://www.upwork.com/nx/search/jobs/?page=1"
            run = store.start("upwork", source)
            task = store.claim(run, "test")
            following = Request(source.replace("page=1", "page=2"))
            store.finish(task, Page(records=[], followups=[following]), first)
            store.finish(store.claim(run, "test"), Page(records=[], followups=[]), second)
            rows = store.db.execute(
                "SELECT body, sha256 FROM responses ORDER BY task_id"
            ).fetchall()
            self.assertEqual([b"", second], [row["body"] for row in rows])
            self.assertEqual(sha256(first).hexdigest(), rows[0]["sha256"])
            store.db.close()

    def test_other_kinds_keep_only_the_receipt(self):
        body = b"<html>job page</html>"
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "queue.sqlite", keep_bodies={"listing"})
            run = store.start("upwork", "https://www.upwork.com/jobs/~01", kind="detail")
            task = store.claim(run, "test")
            store.finish(task, Page(records=[], followups=[]), body, status_code=200)
            row = store.db.execute("SELECT body, sha256, status_code FROM responses").fetchone()
            self.assertEqual(tuple(row), (b"", sha256(body).hexdigest(), 200))
            store.db.close()

    def test_default_store_keeps_raw_bodies(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "queue.sqlite")
            run = store.start("fiverr", "https://www.fiverr.com/categories/x")
            task = store.claim(run, "test")
            store.finish(task, Page(records=[], followups=[]), b"raw")
            self.assertEqual(store.db.execute("SELECT body FROM responses").fetchone()[0], b"raw")
            store.db.close()


if __name__ == "__main__":
    unittest.main()
