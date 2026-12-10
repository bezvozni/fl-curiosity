"""ADR-0018: the media mode is one setting the owner switches by hand; cloud mode moves old
files to an rclone remote, notes them in `offloaded` and keeps their `files` rows."""

import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest

from collector import offload, storage
from collector.site import MEDIA, Site
from collector.storage import reading
from collector.workers import Collector

NOW = 1_800_000_000.0


def fake_site():
    """A site that downloads files; nothing in it is called by these tests."""
    return Site(
        name="test",
        prepare=lambda database: None,
        kinds=None,
        seeds=(),
        order=("page",),
        refresh=lambda kind, data: 0,
        page=lambda url: None,
        queue_url=lambda url: (None, None),
        media=lambda url: (b"", "image/jpeg"),
    )


class SettingsTests(unittest.TestCase):
    def test_default_is_local(self):
        self.assertEqual(offload.settings("fiverr", {}), offload.Settings("local", None, "rclone"))

    def test_off_and_local_need_nothing_else(self):
        self.assertEqual(offload.settings("fiverr", {"FL_CURIOSITY_MEDIA": " OFF "}).mode, "off")
        self.assertEqual(offload.settings("fiverr", {"FL_CURIOSITY_MEDIA": "local"}).remote, None)

    def test_cloud_puts_each_site_in_its_own_folder(self):
        environ = {
            "FL_CURIOSITY_MEDIA": "cloud",
            "FL_CURIOSITY_OFFLOAD": "gdrive:earnings/fl-curiosity/downloads/",
            "FL_CURIOSITY_RCLONE": r"D:\tools\rclone\rclone.exe",
        }
        got = offload.settings("fiverr", environ)
        self.assertEqual(got.remote, "gdrive:earnings/fl-curiosity/downloads/fiverr")
        self.assertEqual(got.rclone, r"D:\tools\rclone\rclone.exe")

    def test_a_mode_that_cannot_work_is_refused(self):
        with self.assertRaises(ValueError):
            offload.settings("fiverr", {"FL_CURIOSITY_MEDIA": "images"})
        with self.assertRaises(ValueError):
            offload.settings("fiverr", {"FL_CURIOSITY_MEDIA": "cloud"})


def fake_rclone(remote_dir, *, fail_after=None, returncode=0):
    """A run() that moves the listed files like `rclone move --files-from` does."""
    calls = []

    def run(command, **_):
        calls.append(command)
        source = Path(command[2])
        names = Path(command[command.index("--files-from") + 1]).read_text(encoding="utf-8").split()
        for n, name in enumerate(names):
            if fail_after is not None and n >= fail_after:
                break
            (source / name).replace(remote_dir / name)
        return subprocess.CompletedProcess(
            command, returncode, "", "quota exceeded" if returncode else ""
        )

    run.calls = calls
    return run


class OffloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.database = root / "site.sqlite"
        storage.prepare(self.database, "")
        self.files = root / "files"
        self.files.mkdir()
        self.remote = root / "remote"
        self.remote.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def file(self, name, size, age):
        path = self.files / name
        path.write_bytes(b"x" * size)
        os.utime(path, (NOW - age, NOW - age))
        return path

    def test_moves_only_complete_old_files_and_notes_them(self):
        self.file("a.mp4", 5, 3600)
        self.file("b.jpg", 3, 3600)
        self.file("new.jpg", 2, 60)  # still fresh
        self.file("c.webp.part", 4, 3600)  # being written
        run = fake_rclone(self.remote)
        result = offload.offload(self.database, self.files, "gdrive:x/fiverr", now=NOW, run=run)
        self.assertEqual(result, {"moved": 2, "bytes": 8})
        self.assertEqual(sorted(p.name for p in self.remote.iterdir()), ["a.mp4", "b.jpg"])
        self.assertEqual(sorted(p.name for p in self.files.iterdir()), ["c.webp.part", "new.jpg"])
        command = run.calls[0]
        self.assertEqual(command[:4], ["rclone", "move", str(self.files), "gdrive:x/fiverr"])
        with reading(self.database) as db:
            rows = db.execute("SELECT path,remote,bytes FROM offloaded ORDER BY path").fetchall()
        self.assertEqual(rows, [("a.mp4", "gdrive:x/fiverr", 5), ("b.jpg", "gdrive:x/fiverr", 3)])

    def test_nothing_to_move_runs_nothing(self):
        self.file("new.jpg", 2, 60)
        run = fake_rclone(self.remote)
        self.assertEqual(
            offload.offload(self.database, self.files, "r:x", now=NOW, run=run),
            {"moved": 0, "bytes": 0},
        )
        self.assertEqual(run.calls, [])

    def test_a_failed_upload_notes_what_moved_and_raises(self):
        self.file("a.mp4", 5, 3600)
        self.file("b.jpg", 3, 3600)
        run = fake_rclone(self.remote, fail_after=1, returncode=7)
        with self.assertRaisesRegex(offload.OffloadError, "exited 7 after 1 files: quota exceeded"):
            offload.offload(self.database, self.files, "r:x", now=NOW, run=run)
        with reading(self.database) as db:
            self.assertEqual(db.execute("SELECT path FROM offloaded").fetchall(), [("a.mp4",)])
        self.assertTrue((self.files / "b.jpg").exists())


class CollectorModeTests(unittest.TestCase):
    def collector(self, environ, root):
        saved = {name: os.environ.get(name) for name in environ}
        os.environ.update(environ)
        try:
            return Collector(
                fake_site(),
                root / "c.sqlite",
                root / "collect",
                files=root / "files",
                media_workers=2,
            )
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    def test_off_starts_no_media_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            collector = self.collector({"FL_CURIOSITY_MEDIA": "off"}, Path(tmp))
        self.assertEqual(collector.media_workers, 0)
        self.assertEqual(MEDIA, "media")

    def test_local_and_cloud_keep_media_workers(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = self.collector({"FL_CURIOSITY_MEDIA": "local"}, Path(tmp))
            cloud = self.collector(
                {"FL_CURIOSITY_MEDIA": "cloud", "FL_CURIOSITY_OFFLOAD": "r:x"}, Path(tmp)
            )
        self.assertEqual(local.media_workers, 2)
        self.assertEqual((cloud.media_workers, cloud.media.remote), (2, "r:x/test"))

    def test_cloud_failure_is_a_trouble_not_a_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            collector = self.collector(
                {"FL_CURIOSITY_MEDIA": "cloud", "FL_CURIOSITY_OFFLOAD": "r:x"}, root
            )
            collector.media = offload.Settings("cloud", "r:x/test", str(root / "no-such-rclone"))
            (root / "files").mkdir()
            old = root / "files" / "a.jpg"
            old.write_bytes(b"x")
            os.utime(old, (0, 0))
            thread = threading.Thread(target=collector.move_files)
            thread.start()
            collector.stopping.set()
            thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(collector.totals["troubles"], 1)
            self.assertTrue(old.exists())


if __name__ == "__main__":
    unittest.main()
