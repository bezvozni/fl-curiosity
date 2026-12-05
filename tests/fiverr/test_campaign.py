"""A campaign authorizes exactly the requested category/filter/sort matrix."""

from contextlib import closing, redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

from fl_curiosity.fiverr.internals.campaign import (
    DIRECTORY,
    FILTERS,
    ROOT,
    SORTS,
    build_plan,
    category_urls,
    from_queue,
    main,
    validate_plan,
)
from fl_curiosity.tests.paths import TMP_DIR


class CampaignTests(unittest.TestCase):
    def setUp(self):
        directory = TMP_DIR / "campaign-tests"
        directory.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=directory)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.queue = self.root / "queue.sqlite"

    def directory(self, paths, *, digest=None, status="done"):
        body = (
            '<link rel="canonical" href="' + DIRECTORY + '"><div class="sitemap">'
            "<h2>Fiverr Gigs ® Directory</h2>"
            + "".join('<a href="https://www.fiverr.com' + p + '">Category</a>' for p in paths)
            + "</div>"
        ).encode()
        with closing(sqlite3.connect(self.queue)) as db, db:
            db.execute("CREATE TABLE tasks(id INTEGER PRIMARY KEY,url TEXT,kind TEXT,status TEXT)")
            db.execute(
                "CREATE TABLE responses(task_id INTEGER,body BLOB,sha256 TEXT,"
                "status_code INTEGER,fetched_at REAL)"
            )
            db.execute("INSERT INTO tasks VALUES(1,?,'listing',?)", (DIRECTORY, status))
            db.execute(
                "INSERT INTO responses VALUES(1,?,?,200,1)",
                (body, digest or hashlib.sha256(body).hexdigest()),
            )

    def test_every_category_level_gets_ten_independent_slices_without_offset(self):
        parent = "/categories/video-animation/video-art"
        first = parent + "/ai-video-art"
        second = parent + "/image-animation"
        logos = "/categories/graphics-design/logos"
        plan = build_plan(
            [
                "/categories/video-animation",
                parent,
                first,
                "https://www.fiverr.com" + second + "?page=1",
                first + "/",
                logos,
            ]
        )
        self.assertEqual(plan["categories"], [logos, parent, first, second])
        self.assertEqual(len(plan["slices"]), 40)
        self.assertEqual(len(set(category_urls(plan))), 40)
        for path in (logos, parent, first, second):
            actual = set()
            for row in plan["slices"]:
                if row["category_path"] != path:
                    continue
                query = parse_qs(urlsplit(row["url"]).query)
                self.assertEqual(
                    query,
                    {
                        "ref": [row["filter_name"] + ":" + row["filter_value"]],
                        "filter": [row["sort"]],
                        "page": ["1"],
                    },
                )
                self.assertEqual(urlsplit(row["url"]).path, path)
                actual.add((row["filter_name"], row["filter_value"], row["sort"]))
            self.assertEqual(
                actual, {(name, value, sort) for name, value in FILTERS for sort in SORTS}
            )

    def test_plan_validation_retains_input_and_requires_complete_exact_matrix(self):
        plan = build_plan([ROOT + "/video-art/ai-video-art"])
        before = deepcopy(plan)
        self.assertIs(validate_plan(plan), plan)
        self.assertEqual(plan, before)
        invalid = []
        for key, value in (
            ("schema_version", True),
            ("root", ROOT + "/other"),
            ("categories", [ROOT]),
            ("slices", plan["slices"][:-1]),
            ("extra", "context"),
        ):
            candidate = deepcopy(plan)
            candidate[key] = value
            invalid.append(candidate)
        candidate = deepcopy(plan)
        candidate["slices"][0]["url"] += "&offset=-20"
        invalid.append(candidate)
        candidate = deepcopy(plan)
        candidate["slices"][0]["filter_value"] = "en"
        invalid.append(candidate)
        for candidate in invalid:
            with self.subTest(candidate=candidate), self.assertRaises(ValueError):
                validate_plan(candidate)

    def test_invalid_or_pre_filtered_discovery_cannot_become_new_authorization(self):
        for address in (
            "https://other.example/categories/video-animation/ai-video",
            "https://user:password@www.fiverr.com/categories/video-animation/ai-video",
            ROOT + "/ai-video?offset=0",
            ROOT + "/ai-video?ref=seller_location:US",
            ROOT + "/ai-video?page=2",
            ROOT + "/ai-video#fragment",
            ROOT + "/ai video",
            None,
            "",
        ):
            with self.subTest(address=address), self.assertRaises(ValueError):
                build_plan([address])
        with self.assertRaisesRegex(ValueError, "categories_missing"):
            build_plan(["/categories/video-animation", "/categories/music-audio"])

    def test_read_only_directory_reuses_canonical_parser_and_selects_nested_depth(self):
        paths = [
            "/categories/video-animation/video-art",
            "/categories/video-animation/video-art/ai-video-art",
            "/categories/music-audio/voice-over",
        ]
        self.directory(paths)
        before = self.queue.read_bytes()
        plan = from_queue(self.queue)
        self.assertEqual(plan["categories"], sorted(paths))
        self.assertEqual(len(plan["slices"]), 30)
        self.assertEqual(self.queue.read_bytes(), before)

    def test_unverified_or_unfinished_directory_is_rejected(self):
        self.directory(["/categories/video-animation/video-art"], digest="bad")
        with self.assertRaisesRegex(ValueError, "hash_mismatch"):
            from_queue(self.queue)
        with closing(sqlite3.connect(self.queue)) as db, db:
            db.execute("UPDATE tasks SET status='blocked'")
        with self.assertRaisesRegex(ValueError, "directory_missing"):
            from_queue(self.queue)

    def test_missing_database_is_not_created(self):
        with self.assertRaises(sqlite3.OperationalError):
            from_queue(self.queue)
        self.assertFalse(self.queue.exists())

    def test_cli_replay_is_idempotent_and_preserves_different_plan(self):
        self.directory(["/categories/video-animation/video-art/ai-video-art"])
        target = self.root / "campaign.json"
        args = ["--queue", str(self.queue), "--output", str(target)]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(args), 0)
        before = target.read_bytes(), target.stat().st_mtime_ns
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(args), 0)
        self.assertEqual((target.read_bytes(), target.stat().st_mtime_ns), before)
        target.write_text(json.dumps({"keep": "existing"}))
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(args), 2)
        self.assertEqual(json.loads(target.read_text()), {"keep": "existing"})


if __name__ == "__main__":
    unittest.main()
