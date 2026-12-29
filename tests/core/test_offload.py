"""ADR-0018: the media mode is one setting the owner switches by hand; cloud mode places old
files by the site's layout, moves them to an rclone remote, notes each in `file_place` and keeps
their `files` rows."""

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from collector import offload, storage, telemetry
from collector.site import MEDIA, Site
from collector.storage import reading, transaction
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
            target = remote_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            (source / name).replace(target)
        return subprocess.CompletedProcess(
            command, returncode, "", "quota exceeded" if returncode else ""
        )

    run.calls = calls
    return run


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


A, B, C = sha("a"), sha("b"), sha("c")


def gallery(db):
    """A site's places: every URL that starts with https://s/gig/ is in alice's gig 7."""
    for (url,) in db.execute("SELECT url FROM placing ORDER BY url"):
        if url.startswith("https://s/gig/"):
            yield offload.Place(url, ("alice", "gigs", offload.entity("Logo design", 7)), 1)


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

    def file(self, name, size, age, url=None):
        path = self.files / name
        path.write_bytes(b"x" * size)
        os.utime(path, (NOW - age, NOW - age))
        if url is not None:
            with transaction(self.database) as db:
                db.execute(
                    "INSERT INTO files VALUES(?,?,?,?,?,?)",
                    (url, name.split(".")[0], name, size, "image/jpeg", "2026-12-10T00:00:00"),
                )
        return path

    def locations(self):
        with reading(self.database) as db:
            return db.execute(
                "SELECT url, location, path FROM file_location ORDER BY url"
            ).fetchall()

    def test_places_files_by_the_site_and_moves_only_complete_old_ones(self):
        self.file(A + ".mp4", 5, 3600, "https://s/gig/Intro%20Clip.mp4")
        self.file(B + ".jpg", 3, 3600, "https://s/other/b.jpg")
        self.file(C + ".jpg", 2, 60, "https://s/gig/new.jpg")  # still fresh
        self.file(sha("d") + ".webp.part", 4, 3600)  # being written
        run = fake_rclone(self.remote)
        result = offload.offload(
            self.database, self.files, "gdrive:x/fiverr", places=gallery, now=NOW, run=run
        )
        self.assertEqual(result, {"placed": 2, "moved": 2, "bytes": 8, "more": False})
        gig = f"alice/gigs/logo-design-7/01-intro-clip-{A[:8]}.mp4"
        self.assertTrue((self.remote / gig).is_file())
        self.assertTrue((self.remote / f"_unlinked/{B}.jpg").is_file())
        left = sorted(p.name for p in self.files.iterdir() if p.is_file())
        self.assertEqual(left, sorted([C + ".jpg", sha("d") + ".webp.part"]))
        command = run.calls[0]
        outbox = str(self.files / "outbox")
        self.assertEqual(command[:4], ["rclone", "move", outbox, "gdrive:x/fiverr"])
        self.assertEqual(
            self.locations(),
            [
                ("https://s/gig/Intro%20Clip.mp4", "cloud", "gdrive:x/fiverr/" + gig),
                ("https://s/gig/new.jpg", "local", C + ".jpg"),
                ("https://s/other/b.jpg", "cloud", f"gdrive:x/fiverr/_unlinked/{B}.jpg"),
            ],
        )

    def test_the_same_file_is_stored_once_for_every_url(self):
        self.file(A + ".jpg", 5, 3600, "https://s/gig/one.jpg")
        with transaction(self.database) as db:
            db.execute(
                "INSERT INTO files VALUES(?,?,?,?,?,?)",
                ("https://s/gig/two.jpg", A, A + ".jpg", 5, "image/jpeg", "2026-12-10"),
            )
        offload.offload(
            self.database, self.files, "r:x", places=gallery, now=NOW, run=fake_rclone(self.remote)
        )
        paths = {path for _, _, path in self.locations()}
        self.assertEqual(len(paths), 1)
        # Downloaded again under a new URL: the copy goes to the same place, nothing new.
        self.file(A + ".jpg", 5, 3600, "https://s/gig/three.jpg")
        offload.offload(
            self.database, self.files, "r:x", places=gallery, now=NOW, run=fake_rclone(self.remote)
        )
        self.assertEqual({path for _, _, path in self.locations()}, paths)
        self.assertEqual(len([p for p in self.remote.rglob("*") if p.is_file()]), 1)

    def test_nothing_to_move_runs_nothing(self):
        self.file("new.jpg", 2, 60)
        run = fake_rclone(self.remote)
        self.assertEqual(
            offload.offload(self.database, self.files, "r:x", now=NOW, run=run),
            {"placed": 0, "moved": 0, "bytes": 0, "more": False},
        )
        self.assertEqual(run.calls, [])

    def test_the_backlog_goes_in_batches(self):
        for name in (A, B, C):
            self.file(name + ".jpg", 1, 3600, f"https://s/other/{name}.jpg")
        run = fake_rclone(self.remote)
        first = offload.offload(self.database, self.files, "r:x", now=NOW, batch=2, run=run)
        second = offload.offload(self.database, self.files, "r:x", now=NOW, batch=2, run=run)
        self.assertEqual((first["moved"], first["more"]), (2, True))
        self.assertEqual((second["moved"], second["more"]), (1, False))
        self.assertEqual({location for _, location, _ in self.locations()}, {"cloud"})

    def test_a_failed_upload_notes_what_moved_and_retries_the_rest(self):
        self.file(A + ".mp4", 5, 3600, "https://s/a.mp4")
        self.file(B + ".jpg", 3, 3600, "https://s/b.jpg")
        run = fake_rclone(self.remote, fail_after=1, returncode=7)
        with self.assertRaisesRegex(offload.OffloadError, "exited 7 after 1 files: quota exceeded"):
            offload.offload(self.database, self.files, "r:x", now=NOW, run=run)
        self.assertEqual(
            sorted(location for _, location, _ in self.locations()), ["cloud", "outbox"]
        )
        self.assertEqual(len(offload.waiting(self.files / "outbox")), 1)
        again = offload.offload(
            self.database, self.files, "r:x", now=NOW, run=fake_rclone(self.remote)
        )
        self.assertEqual((again["placed"], again["moved"]), (0, 1))
        self.assertEqual([location for _, location, _ in self.locations()], ["cloud", "cloud"])

    def test_rclone_is_paced_limited_and_logged(self):
        """Issue #22: rclone reports progress to the collector log, has a time limit and keeps
        the measured pacing."""
        self.file(A + ".jpg", 5, 3600, "https://s/a.jpg")
        seen = {}
        move = fake_rclone(self.remote)

        def run(command, *, timeout, echo):
            seen.update(timeout=timeout)
            echo("Transferred: 1 / 1, 100%")
            return move(command)

        with self.assertLogs("fl_curiosity", "INFO") as logs:
            offload.offload(self.database, self.files, "r:x/test", now=NOW, run=run)
        command = move.calls[0]
        for option in ("--transfers", "--checkers", "--tpslimit", "--no-update-dir-modtime"):
            self.assertIn(option, command)
        self.assertEqual(command[command.index("--log-level") + 1], "NOTICE")
        self.assertEqual(command[command.index("--stats") + 1], "1m")
        self.assertEqual(command[command.index("--max-duration") + 1], "50m")
        self.assertEqual(command[command.index("--cutoff-mode") + 1], "soft")
        self.assertEqual(seen["timeout"], 80 * 60)  # 50 min soft limit, 30 min to finish
        text = "\n".join(logs.output)
        self.assertIn("test offload: 1 files placed, uploading 1 (5 bytes) to r:x/test", text)
        self.assertIn("test rclone: Transferred: 1 / 1, 100%", text)
        self.assertIn("test offload: 1 files (5 bytes) moved", text)
        self.assertEqual(telemetry.OUTBOX["test"], 0)

    def test_the_time_limit_is_not_a_failure_and_the_next_batch_goes_on(self):
        self.file(A + ".jpg", 5, 3600, "https://s/a.jpg")
        self.file(B + ".jpg", 3, 3600, "https://s/b.jpg")
        run = fake_rclone(self.remote, fail_after=1, returncode=offload.DURATION_EXCEEDED)
        cut = offload.offload(self.database, self.files, "r:x/cut", now=NOW, run=run)
        self.assertEqual((cut["moved"], cut["more"]), (1, True))
        self.assertEqual(telemetry.OUTBOX["cut"], 1)
        again = offload.offload(
            self.database, self.files, "r:x/cut", now=NOW, run=fake_rclone(self.remote)
        )
        self.assertEqual((again["moved"], again["more"]), (1, False))

    def test_a_crash_before_the_rename_keeps_the_placed_path(self):
        self.file(A + ".jpg", 5, 3600, "https://s/gig/one.jpg")
        with transaction(self.database) as db:
            db.execute(
                "INSERT INTO file_place VALUES(?,?,?,?,?,?)",
                (A, "outbox", "earlier/path.jpg", None, 5, "2026-12-10"),
            )
        offload.offload(
            self.database, self.files, "r:x", places=gallery, now=NOW, run=fake_rclone(self.remote)
        )
        self.assertTrue((self.remote / "earlier/path.jpg").is_file())

    def test_one_content_under_two_extensions_is_placed_once(self):
        self.file(A + ".jpg", 5, 3600, "https://s/gig/one.jpg")
        self.file(A + ".bin", 5, 3600)
        result = offload.offload(
            self.database, self.files, "r:x", places=gallery, now=NOW, run=fake_rclone(self.remote)
        )
        self.assertEqual(result["moved"], 1)
        self.assertEqual([p for p in self.files.iterdir() if p.is_file()], [])
        with reading(self.database) as db:
            self.assertEqual(db.execute("SELECT location FROM file_place").fetchall(), [("cloud",)])

    def test_files_uploaded_before_a_stop_are_marked_cloud_next_run(self):
        self.file(A + ".jpg", 5, 3600, "https://s/gig/one.jpg")

        def killed(command, **_):  # rclone uploads the file, then the collector is killed
            fake_rclone(self.remote)(command)
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            offload.offload(self.database, self.files, "r:x", places=gallery, now=NOW, run=killed)
        self.assertEqual([location for _, location, _ in self.locations()], ["outbox"])
        offload.offload(self.database, self.files, "r:x", now=NOW, run=fake_rclone(self.remote))
        self.assertEqual([location for _, location, _ in self.locations()], ["cloud"])

    def test_a_file_that_cannot_be_renamed_does_not_hold_back_the_rest(self):
        self.file(A + ".jpg", 5, 3600, "https://s/a.jpg")
        self.file(B + ".jpg", 3, 3600, "https://s/b.jpg")
        real = os.replace

        def replace(source, target):
            if Path(source).name.startswith(A):
                raise PermissionError("in use")
            return real(source, target)

        with mock.patch("collector.offload.os.replace", replace):
            with self.assertRaisesRegex(offload.OffloadError, "1 files not renamed"):
                offload.offload(
                    self.database, self.files, "r:x", now=NOW, run=fake_rclone(self.remote)
                )
        self.assertTrue((self.remote / f"_unlinked/{B}.jpg").is_file())
        again = offload.offload(
            self.database, self.files, "r:x", now=NOW, run=fake_rclone(self.remote)
        )
        self.assertEqual(again["moved"], 1)
        self.assertEqual({location for _, location, _ in self.locations()}, {"cloud"})


class PathTests(unittest.TestCase):
    def test_names_are_readable_and_safe(self):
        self.assertEqual(offload.segment("Логотип: Ёлка / v2?"), "логотип-ёлка-v2")
        self.assertEqual(offload.segment("CON"), "con-")
        self.assertEqual(offload.entity("", 42), "42")
        self.assertEqual(offload.url_name("https://h/a/My%20File.final.PNG?x=1"), "My File.final")

    def test_a_path_is_never_longer_than_the_limit(self):
        place = offload.Place(
            "https://h/" + "n" * 300 + ".jpg", ("s" * 200, "gigs", "t" * 200), 3, None
        )
        path = offload.placed_path(place, A, ".jpg", 160)
        self.assertLessEqual(len(path), 160)
        self.assertTrue(path.startswith("s" * 60 + "/gigs/" + "t" * 60 + "/03-nnn"))
        self.assertTrue(path.endswith(A[:8] + ".jpg"))
        deep = offload.Place("https://h/x.jpg", ("a" * 60,) * 5)
        self.assertEqual(offload.placed_path(deep, A, ".jpg", 100), f"_unlinked/{A}.jpg")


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


class RunRcloneTests(unittest.TestCase):
    """The real runner, with a local program in place of rclone (no network)."""

    def test_every_line_reaches_echo_as_it_comes(self):
        lines = []
        code = "print('first'); print(''); print('second'); raise SystemExit(3)"
        done = offload.run_rclone([sys.executable, "-c", code], timeout=60, echo=lines.append)
        self.assertEqual(lines, ["first", "second"])
        self.assertEqual(done.returncode, 3)
        self.assertEqual(done.stderr, "first\nsecond")

    def test_a_hung_run_is_killed(self):
        code = "import time; print('started', flush=True); time.sleep(60)"
        lines = []
        done = offload.run_rclone([sys.executable, "-c", code], timeout=1, echo=lines.append)
        self.assertEqual(done.returncode, -9)
        self.assertEqual(lines, ["started"])
        self.assertIn("killed after 1 s", done.stderr)


class FakeClock:
    """Wall and monotonic clocks a fake stop event moves; sleep adds a jump to one wait."""

    def __init__(self, sleeps=None, *, stop_after=None):
        self.wall = 1_000.0
        self.monotonic = 5.0
        self.sleeps = dict(sleeps or {})  # {wait number: (wall jump, monotonic jump)}
        self.waits = []
        self.stop_after = stop_after

    def wait(self, seconds):
        self.waits.append(seconds)
        jump = self.sleeps.get(len(self.waits), (0, 0))
        self.wall += seconds + jump[0]
        self.monotonic += seconds + jump[1]
        return self.stop_after is not None and len(self.waits) >= self.stop_after

    def rest(self, seconds, **options):
        return offload.rest(
            self, seconds, wall=lambda: self.wall, monotonic=lambda: self.monotonic, **options
        )


class RestTests(unittest.TestCase):
    """Issue #26: the wait between batches ends when the machine wakes from a sleep."""

    def test_a_full_wait_goes_in_steps(self):
        clock = FakeClock()
        self.assertEqual(clock.rest(150, step=60), 0)
        self.assertEqual(clock.waits, [60, 60, 30])

    def test_a_sleep_seen_by_the_wall_clock_ends_the_wait(self):
        clock = FakeClock({2: (7200, 0)})  # monotonic time that stops during sleep
        self.assertEqual(clock.rest(3600, step=60), 7200)
        self.assertEqual(len(clock.waits), 2)

    def test_a_sleep_seen_by_the_monotonic_clock_ends_the_wait(self):
        clock = FakeClock({1: (0, 900)})
        self.assertEqual(clock.rest(3600, step=60), 900)

    def test_a_small_delay_is_not_a_sleep(self):
        clock = FakeClock({1: (100, 100)})
        self.assertEqual(clock.rest(120, step=60, gap=120), 0)
        self.assertEqual(clock.waits, [60, 60])

    def test_a_stop_ends_the_wait(self):
        clock = FakeClock(stop_after=1)
        self.assertEqual(clock.rest(3600, step=60), 0)
        self.assertEqual(clock.waits, [60])

    def test_no_wait_waits_nothing(self):
        clock = FakeClock()
        self.assertEqual(clock.rest(0), 0)
        self.assertEqual(clock.waits, [])

    def test_retries_double_up_to_the_hour(self):
        self.assertEqual(
            [offload.retry_after(n) for n in range(1, 7)], [300, 600, 1200, 2400, 3600, 3600]
        )


class MoveFilesTests(unittest.TestCase):
    """Issue #26: a failed batch is tried again within minutes; a good one resets that."""

    def test_failures_retry_soon_and_a_success_waits_the_hour(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            saved = os.environ.get("FL_CURIOSITY_MEDIA")
            os.environ["FL_CURIOSITY_MEDIA"] = "local"
            try:
                collector = Collector(fake_site(), root / "c.sqlite", root / "collect")
            finally:
                if saved is None:
                    os.environ.pop("FL_CURIOSITY_MEDIA")
                else:
                    os.environ["FL_CURIOSITY_MEDIA"] = saved
            collector.media = offload.Settings("cloud", "r:x/test", "rclone")
            answers = [
                offload.OffloadError("rclone exited -9"),
                offload.OffloadError("rclone exited 1073807364"),
                {"placed": 0, "moved": 0, "bytes": 0, "more": False},
                offload.OffloadError("rclone exited 1"),
            ]
            waits = []

            def batch(*_, **__):
                answer = answers.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                return answer

            def rest(stopping, seconds):
                waits.append(seconds)
                if not answers:
                    stopping.set()
                return 0

            with mock.patch.object(offload, "offload", batch):
                with mock.patch.object(offload, "rest", rest):
                    collector.move_files()
        self.assertEqual(waits, [300, 600, 3600, 300])
        self.assertEqual(collector.totals["troubles"], 3)
