"""Freelancehunt files in cloud storage are laid out by freelancer, work and project
(db/places.py, ADR-0018)."""

import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from collector import offload
from collector.storage import reading
from freelancehunt.collect import site
from freelancehunt.db.core import prepare
from tests.fiverr.test_places import AT, NOW, TRIGGERS, moved, sha


class FreelancehuntPlacesTests(unittest.TestCase):
    def test_works_go_under_the_freelancer_and_attachments_under_the_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database = root / "freelancehunt.sqlite"
            prepare(database)
            files = root / "files"
            files.mkdir()
            remote = root / "remote"
            remote.mkdir()
            work = "https://content.freelancehunt.com/work/clip.mp4"
            attachment = "https://content.freelancehunt.com/project/a1b2/file.pdf"
            db = sqlite3.connect(database)  # foreign keys and rules off: only what places reads
            for (trigger,) in db.execute(TRIGGERS).fetchall():
                db.execute(f'DROP TRIGGER "{trigger}"')
            for url, extension in ((work, ".mp4"), (attachment, ".pdf")):
                name = sha(url) + extension
                (files / name).write_bytes(b"x")
                os.utime(files / name, (0, 0))
                db.execute(
                    "INSERT INTO files VALUES(?,?,?,?,?,?)",
                    (url, sha(url), name, 1, "video/mp4", AT),
                )
            db.execute(
                "INSERT INTO work_version(version_id,work_id,observed_at,last_seen_at,content_hash,"
                "url,freelancer_login,title) VALUES(1,55,?,?,'h','u','ivan','Монтаж ролика')",
                (AT, AT),
            )
            db.execute("INSERT INTO work_media VALUES(1,2,'video',?)", (work,))
            db.execute(
                "INSERT INTO project_page_version(version_id,project_id,observed_at,last_seen_at,"
                "content_hash,title) VALUES(1,777,?,?,'h','Сайт под ключ')",
                (AT, AT),
            )
            db.execute(
                "INSERT INTO project_attachment VALUES(1,1,?,'Техзадание v2.pdf')", (attachment,)
            )
            db.commit()
            db.close()
            offload.offload(database, files, str(remote), places=site().places, now=NOW, run=moved)
            with reading(database) as db:
                got = dict(db.execute("SELECT url, path FROM file_location").fetchall())
            prefix = str(remote) + "/"
            self.assertEqual(
                got,
                {
                    work: prefix + f"ivan/works/монтаж-ролика-55/02-clip-{sha(work)[:8]}.mp4",
                    attachment: prefix
                    + f"projects/сайт-под-ключ-777/01-техзадание-v2-{sha(attachment)[:8]}.pdf",
                },
            )


if __name__ == "__main__":
    unittest.main()
