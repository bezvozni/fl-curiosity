"""Fiverr files in cloud storage are laid out by seller and entity (db/places.py, ADR-0018)."""

import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from collector import offload
from collector.storage import reading
from fiverr.collect import site
from fiverr.db.core import prepare

NOW = 1_800_000_000.0
AT = "2026-12-10T00:00:00+00:00"
TRIGGERS = "SELECT name FROM sqlite_master WHERE type='trigger'"


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def moved(command, **_):
    """rclone move --files-from, on the local disk."""
    source, remote = Path(command[2]), Path(command[3])
    for name in Path(command[command.index("--files-from") + 1]).read_text("utf-8").split():
        (remote / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).replace(remote / name)
    return subprocess.CompletedProcess(command, 0, "", "")


class FiverrPlacesTests(unittest.TestCase):
    def test_gig_portfolio_and_profile_files_go_under_the_seller(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database = root / "fiverr.sqlite"
            prepare(database)
            files = root / "files"
            files.mkdir()
            remote = root / "remote"
            urls = {
                "https://fiverr-res.cloudinary.com/v1/attachments/gig/Cover%20Shot.jpg": ".jpg",
                "https://fiverr-res.cloudinary.com/v1/attachments/intro/hello.mp4": ".mp4",
                "https://fiverr-res.cloudinary.com/v1/portfolio/item-1.png": ".png",
                "https://fiverr-res.cloudinary.com/v1/profile/avatar.jpg": ".jpg",
            }
            db = sqlite3.connect(database)  # foreign keys and rules off: only what places reads
            for (trigger,) in db.execute(TRIGGERS).fetchall():
                db.execute(f'DROP TRIGGER "{trigger}"')
            for url, extension in urls.items():
                name = sha(url) + extension
                (files / name).write_bytes(b"x")
                os.utime(files / name, (0, 0))
                db.execute(
                    "INSERT INTO files VALUES(?,?,?,?,?,?)",
                    (url, sha(url), name, 1, "image/jpeg", AT),
                )
            gig_url = "https://www.fiverr.com/alice/design-a-modern-logo?context=1"
            db.execute(
                "INSERT INTO gig_version(version_id,gig_id,observed_at,last_seen_at,content_hash,"
                "seller_username,url) VALUES(1,123,?,?,'h','alice',?)",
                (AT, AT, gig_url),
            )
            gig, intro, item, avatar = urls
            db.executemany(
                "INSERT INTO gig_media(version_id,position,scope,url) VALUES(1,?,?,?)",
                [(1, "gig_gallery", gig), (2, "seller_intro_video", intro)],
            )
            db.execute(
                "INSERT INTO portfolio_project_version(version_id,project_id,observed_at,"
                "last_seen_at,content_hash,seller_username,title) "
                "VALUES(1,'p9',?,?,'h','alice','Brand book')",
                (AT, AT),
            )
            db.execute(
                "INSERT INTO portfolio_item(version_id,position,media_url) VALUES(1,4,?)", (item,)
            )
            db.execute(
                "INSERT INTO seller_version(version_id,username,observed_at,last_seen_at,"
                "content_hash,profile_image_url) VALUES(1,'alice',?,?,'h',?)",
                (AT, AT, avatar),
            )
            db.commit()
            db.close()
            remote.mkdir()
            offload.offload(database, files, str(remote), places=site().places, now=NOW, run=moved)
            with reading(database) as db:
                got = dict(db.execute("SELECT url, path FROM file_location").fetchall())
            prefix = str(remote) + "/"
            self.assertEqual(
                got,
                {
                    gig: prefix
                    + f"alice/gigs/design-a-modern-logo-123/01-cover-shot-{sha(gig)[:8]}.jpg",
                    intro: prefix + f"alice/profile/02-hello-{sha(intro)[:8]}.mp4",
                    item: prefix + f"alice/portfolio/brand-book-p9/04-item-1-{sha(item)[:8]}.png",
                    avatar: prefix + f"alice/profile/01-avatar-{sha(avatar)[:8]}.jpg",
                },
            )
            for path in got.values():
                self.assertTrue(Path(path).is_file())


if __name__ == "__main__":
    unittest.main()
