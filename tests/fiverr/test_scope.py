"""Category selection reuses native Fiverr tasks and saved captures without network access."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fl_curiosity.model import Page, Request
from fl_curiosity.fiverr import parser
from fl_curiosity.fiverr.internals.scope import CategoryScope, ScopedStore, validate_categories
from fl_curiosity.tests.paths import TMP_DIR

CATEGORY_A = "https://www.fiverr.com/categories/video/editing?page=1"
CATEGORY_B = "https://www.fiverr.com/categories/video/animation?page=1"
GIG = "https://www.fiverr.com/editor/edit-video"
OTHER = "https://www.fiverr.com/another/animate-video"
PROJECT = "https://www.fiverr.com/portfolio/api/sellers/editor/projects/first"
# Every gig page leads to its seller's profile; it is the one new task a done gig adds.
SELLER = "https://www.fiverr.com/editor"


def listing():
    return json.dumps(
        {
            "listingAttributes": {"page": 1},
            "rawListingData": {"has_more": False},
            "listings": [
                {"gigs": [{"gig_id": 1, "title": "Edit", "gig_url": GIG, "seller_name": "editor"}]}
            ],
        }
    ).encode()


def detail():
    return json.dumps(
        {
            "general": {"gigId": 1, "sellerId": 2, "gigTitle": "Edit"},
            "seller": {"user": {"id": 2, "name": "editor"}},
            "gallery": {"slides": []},
        }
    ).encode()


class ScopeTests(unittest.TestCase):
    def setUp(self):
        directory = TMP_DIR / "scope-tests"
        directory.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=directory)
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = ScopedStore(self.root / "queue.sqlite")
        self.addCleanup(lambda: self.store.close())
        self.attach_details()
        self.run_a = self.store.start(parser.NAME, CATEGORY_A)
        self.run_b = self.store.start(parser.NAME, CATEGORY_B)
        self.collection_id = "existing-collection"

    def attach_details(self):
        self.store.db.execute("ATTACH DATABASE ? AS details", (str(self.root / "details.sqlite"),))
        with self.store.db:
            self.store.db.execute(
                "CREATE TABLE IF NOT EXISTS details.observations("
                "observation_id TEXT PRIMARY KEY,run_id TEXT,context_json TEXT)"
            )

    def add_task(self, run_id, url, kind="detail"):
        with self.store.db:
            self.store.db.execute(
                "INSERT INTO tasks(run_id,url,kind) VALUES(?,?,?)", (run_id, url, kind)
            )
        return self.store.db.execute(
            "SELECT id FROM tasks WHERE run_id=? AND url=? AND kind=?", (run_id, url, kind)
        ).fetchone()[0]

    def finish(self, run_id, url, kind, body, *, page=None):
        task_id = self.store.db.execute(
            "SELECT id FROM tasks WHERE run_id=? AND url=? AND kind=?", (run_id, url, kind)
        ).fetchone()[0]
        task = self.store.claim(run_id, "fixture", task_id=task_id)
        # The native catalogue can suppress duplicate followups already stored in another run.
        page = page if page is not None else parser.parse(body, url, kind)
        self.store.finish(task, page, body, follow=False)
        return task_id

    def linked_pending(self):
        shared = self.add_task(self.run_b, GIG)
        other = self.add_task(self.run_b, OTHER)
        self.finish(self.run_a, CATEGORY_A, "listing", listing())
        scope = CategoryScope(self.store, [CATEGORY_A], self.collection_id)
        return scope, shared, other

    def task_of(self, url):
        return self.store.db.execute("SELECT id FROM tasks WHERE url=?", (url,)).fetchone()[0]

    def pending_urls(self, scope):
        return [
            row[0]
            for row in self.store.db.execute(
                "SELECT t.url FROM fiverr_category_scope_tasks s JOIN tasks t ON t.id=s.task_id "
                "WHERE s.scope_id=? AND t.status IN ('pending','running') ORDER BY t.id",
                (scope.scope_id,),
            )
        ]

    def members(self, scope):
        return {
            row[0]
            for row in self.store.db.execute(
                "SELECT task_id FROM fiverr_category_scope_tasks WHERE scope_id=?",
                (scope.scope_id,),
            )
        }

    def test_validate_categories_keeps_exact_ordered_native_urls_and_deduplicates(self):
        second = CATEGORY_A + "&offset=-21"
        self.assertIsNone(validate_categories(None))
        self.assertEqual(
            validate_categories([CATEGORY_B, CATEGORY_A, CATEGORY_B, second]),
            (CATEGORY_B, CATEGORY_A, second),
        )

    def test_validate_categories_rejects_invalid_container_or_native_url(self):
        for categories in (
            [],
            CATEGORY_A,
            {CATEGORY_A},
            [None],
            [""],
            ["https://evil.example/categories/video/editing?page=1"],
            [CATEGORY_A.replace("https://", "http://")],
            [CATEGORY_A.replace("www.fiverr.com", "user:secret@www.fiverr.com")],
            [CATEGORY_A.replace("www.fiverr.com", "@www.fiverr.com")],
            [CATEGORY_A + "#fragment"],
            [CATEGORY_A + "#"],
            [CATEGORY_A + "\n"],
            [GIG],
            ["https://www.fiverr.com/categories/../account?page=1"],
        ):
            with self.subTest(categories=categories), self.assertRaises(ValueError):
                validate_categories(categories)

    def test_unknown_category_and_root_mismatch_fail_closed(self):
        for categories, roots in (
            (None, None),
            (["https://www.fiverr.com/categories/video/unknown?page=1"], None),
            ([CATEGORY_A], [self.run_b]),
            ([CATEGORY_A, CATEGORY_B], [self.run_a]),
            ([CATEGORY_A], ["missing"]),
        ):
            with self.subTest(categories=categories), self.assertRaises(ValueError):
                CategoryScope(self.store, categories, self.collection_id, root_run_ids=roots)

    def test_scope_id_uses_ordered_categories_and_existing_collection_identity(self):
        scope = CategoryScope(self.store, [CATEGORY_A, CATEGORY_A], self.collection_id)
        expected = hashlib.sha256(
            json.dumps((CATEGORY_A,), separators=(",", ":")).encode()
        ).hexdigest()
        self.assertEqual(scope.scope_id, expected)
        self.assertEqual(
            CategoryScope(self.store, [CATEGORY_A], self.collection_id).scope_id, expected
        )
        ordered = CategoryScope(self.store, [CATEGORY_A, CATEGORY_B], self.collection_id)
        reversed_scope = CategoryScope(self.store, [CATEGORY_B, CATEGORY_A], self.collection_id)
        self.assertNotEqual(ordered.scope_id, reversed_scope.scope_id)
        with self.assertRaisesRegex(ValueError, "scope_identity_mismatch"):
            CategoryScope(self.store, [CATEGORY_A], "another-collection")

    def test_cached_cross_category_detail_reuses_ids_and_responses_without_http(self):
        shared = self.add_task(self.run_b, GIG)
        self.finish(self.run_b, GIG, "detail", detail())
        root = self.finish(self.run_a, CATEGORY_A, "listing", listing())
        tasks = [tuple(row) for row in self.store.db.execute("SELECT * FROM tasks ORDER BY id")]
        captures = [tuple(row) for row in self.store.db.execute("SELECT * FROM responses")]
        scope = CategoryScope(self.store, [CATEGORY_A], self.collection_id)
        seller = self.task_of(SELLER)
        self.assertEqual(self.members(scope), {root, shared, seller})
        self.assertEqual(scope.pending(), 1)
        self.assertEqual(scope.run_ids(), [self.run_b])
        self.assertEqual(
            [
                tuple(row)
                for row in self.store.db.execute(
                    "SELECT * FROM tasks WHERE id!=? ORDER BY id", (seller,)
                )
            ],
            tasks,
        )
        self.assertEqual(
            [tuple(row) for row in self.store.db.execute("SELECT * FROM responses")], captures
        )

    def test_done_detail_is_preferred_over_an_older_pending_duplicate(self):
        pending = self.add_task(self.run_b, GIG)
        category_c = "https://www.fiverr.com/categories/video/third?page=1"
        run_c = self.store.start(parser.NAME, category_c)
        complete = self.add_task(run_c, GIG)
        self.finish(run_c, GIG, "detail", detail())
        self.finish(self.run_a, CATEGORY_A, "listing", listing())
        scope = CategoryScope(self.store, [CATEGORY_A], self.collection_id)
        self.assertIn(complete, self.members(scope))
        self.assertNotIn(pending, self.members(scope))
        self.assertEqual(self.pending_urls(scope), [SELLER])

    def test_scoped_claim_never_takes_unrelated_tasks_in_the_shared_run(self):
        scope, shared, other = self.linked_pending()
        self.store.scope = scope
        self.assertEqual(scope.run_ids(), [self.run_b])
        self.assertEqual(scope.pending(), 1)
        task = self.store.claim(self.run_b, "selected")
        self.assertEqual(task["id"], shared)
        self.assertIsNone(self.store.claim(self.run_b, "not-selected", task_id=other))
        self.store.finish(task, parser.parse(detail(), GIG, "detail"), detail(), follow=False)
        scope.sync()
        self.assertEqual(self.pending_urls(scope), [SELLER])
        self.store.scope = None
        seller = self.store.claim(self.run_b, "seller", task_id=self.task_of(SELLER))
        self.store.fail(seller, "not fetched in this test", permanent=True)
        self.store.scope = scope
        self.assertIsNone(self.store.claim(self.run_b, "not-selected"))
        self.assertEqual(
            self.store.db.execute("SELECT status FROM tasks WHERE id=?", (other,)).fetchone()[0],
            "pending",
        )
        self.store.scope = None
        broad = self.store.claim(self.run_b, "normal")
        self.assertEqual(broad["kind"], "listing")

    def test_killed_authorized_claim_is_taken_after_restart(self):
        scope, shared, other = self.linked_pending()
        self.store.scope = scope
        first = self.store.claim(self.run_b, "crashed", now=100)
        self.assertEqual(first["id"], shared)
        self.assertIsNone(self.store.claim(self.run_b, "early", now=10**9))
        self.store.reset_running([self.run_b])
        resumed = self.store.claim(self.run_b, "resumed", now=102)
        self.assertEqual(resumed["id"], shared)
        self.assertEqual(resumed["attempts"], 2)
        self.assertEqual(resumed["owner"], "resumed")
        self.assertEqual(
            self.store.db.execute("SELECT attempts FROM tasks WHERE id=?", (other,)).fetchone()[0],
            0,
        )

    def test_missing_followup_uses_original_parent_run_and_graph_survives_reopen(self):
        original = parser.parse

        def parse_saved(body, url, kind):
            if url == GIG:
                return Page([], [Request(PROJECT, "detail")])
            if url == PROJECT:
                return Page([], [])
            return original(body, url, kind)

        with patch("fl_curiosity.fiverr.internals.scope.parser.parse", side_effect=parse_saved):
            shared = self.add_task(self.run_b, GIG)
            # The detail body is not kept: its follow-ups are saved when it is finished.
            self.finish(self.run_b, GIG, "detail", detail())
            root = self.finish(self.run_a, CATEGORY_A, "listing", listing())
            scope = CategoryScope(self.store, [CATEGORY_A], self.collection_id)
            child = self.store.db.execute(
                "SELECT id,run_id FROM tasks WHERE url=?", (PROJECT,)
            ).fetchone()
            self.assertEqual(child[1], self.run_b)
            self.assertEqual(self.members(scope), {root, shared, child[0]})
            self.assertEqual(scope.pending(), 1)
            self.finish(self.run_b, PROJECT, "detail", b"{}", page=Page([], []))
            scope.sync()
        graph = [
            tuple(row)
            for row in self.store.db.execute(
                "SELECT parent_task_id,child_task_id FROM fiverr_category_scope_links "
                "WHERE scope_id=? ORDER BY parent_task_id,child_task_id",
                (scope.scope_id,),
            )
        ]
        task_ids = [row[0] for row in self.store.db.execute("SELECT id FROM tasks ORDER BY id")]
        self.store.close()
        self.store = ScopedStore(self.root / "queue.sqlite")
        self.attach_details()
        with patch(
            "fl_curiosity.fiverr.internals.scope.parser.parse", side_effect=AssertionError("cached")
        ):
            reopened = CategoryScope(self.store, [CATEGORY_A], self.collection_id)
            reopened.sync()
        self.assertEqual(reopened.pending(), 0)
        self.assertEqual(
            [
                tuple(row)
                for row in self.store.db.execute(
                    "SELECT parent_task_id,child_task_id FROM fiverr_category_scope_links "
                    "WHERE scope_id=? ORDER BY parent_task_id,child_task_id",
                    (reopened.scope_id,),
                )
            ],
            graph,
        )
        self.assertEqual(
            [row[0] for row in self.store.db.execute("SELECT id FROM tasks ORDER BY id")], task_ids
        )

    def test_invalid_saved_followup_cannot_authorize_or_insert_a_task(self):
        self.finish(self.run_a, CATEGORY_A, "listing", listing())
        before = self.store.db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        for request in (Request("https://evil.example/gig", "detail"), Request(GIG, "unknown")):
            with (
                self.subTest(request=request),
                patch(
                    "fl_curiosity.fiverr.internals.scope.parser.parse",
                    return_value=Page([], [request]),
                ),
                self.assertRaises(ValueError),
            ):
                CategoryScope(self.store, [CATEGORY_A], self.collection_id)
            self.assertEqual(
                self.store.db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], before
            )

    def test_listing_navigation_cannot_broaden_selected_category_paths(self):
        self.finish(self.run_a, CATEGORY_A, "listing", listing())
        pagination = CATEGORY_A.replace("page=1", "page=2&offset=-21")
        descendant = "https://www.fiverr.com/categories/video/editing/color-grading?page=1"
        near_prefix = "https://www.fiverr.com/categories/video/editing-other?page=1"
        requests = [
            Request(pagination),
            Request(descendant),
            Request(CATEGORY_B),
            Request(near_prefix),
            Request("https://www.fiverr.com/search/gigs?query=video"),
            Request(GIG, "detail"),
        ]
        with patch(
            "fl_curiosity.fiverr.internals.scope.parser.parse", return_value=Page([], requests)
        ):
            scope = CategoryScope(self.store, [CATEGORY_A], self.collection_id)
        permitted = {
            row[0]
            for row in self.store.db.execute(
                "SELECT t.url FROM tasks t JOIN fiverr_category_scope_tasks s ON s.task_id=t.id "
                "WHERE s.scope_id=?",
                (scope.scope_id,),
            )
        }
        self.assertEqual(permitted, {CATEGORY_A, pagination, descendant, GIG})
        self.assertNotIn(CATEGORY_B, permitted)

    def test_real_paginated_listing_is_complete_and_queues_page_without_offset(self):
        data = json.loads(listing())
        data["rawListingData"] = {"has_more": True, "next_page_offset": -37}
        body = json.dumps(data).encode()
        page = parser.parse(body, CATEGORY_A, "listing")
        self.assertTrue(page.complete)
        pagination = next(request.url for request in page.followups if request.kind == "listing")
        self.finish(self.run_a, CATEGORY_A, "listing", body)
        scope = CategoryScope(self.store, [CATEGORY_A], self.collection_id)
        self.assertIn("page=2", pagination)
        self.assertNotIn("offset=", pagination)
        row = self.store.db.execute(
            "SELECT id,run_id FROM tasks WHERE url=? AND kind='listing'", (pagination,)
        ).fetchone()
        self.assertEqual(row[1], self.run_a)
        self.assertIn(row[0], self.members(scope))

    def test_invalid_root_task_or_claim_kind_fails_closed(self):
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET kind='unknown' WHERE run_id=?", (self.run_a,))
        with self.assertRaisesRegex(ValueError, "invalid_scope_task_kind"):
            CategoryScope(self.store, [CATEGORY_A], self.collection_id)
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET kind='listing' WHERE run_id=?", (self.run_a,))
        scope = CategoryScope(self.store, [CATEGORY_A], self.collection_id)
        self.store.scope = scope
        with self.assertRaisesRegex(ValueError, "invalid_task_kinds"):
            self.store.claim(self.run_a, "invalid", kinds=("unknown",))

    def test_new_root_tasks_become_authorized_on_sync(self):
        scope = CategoryScope(self.store, [CATEGORY_A], self.collection_id)
        added = self.add_task(self.run_a, OTHER)
        scope.sync()
        self.assertIn(added, self.members(scope))
        self.assertEqual(scope.pending(), 2)

    def test_scheduling_future_pending_waits_and_ready_pending_keeps_native_selection(self):
        scope = CategoryScope(self.store, [CATEGORY_A], self.collection_id)
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET ready_at=110 WHERE run_id=?", (self.run_a,))
        changes = self.store.db.total_changes
        with patch.object(scope, "sync", side_effect=AssertionError("scheduling must not sync")):
            with patch("fl_curiosity.fiverr.internals.scope.time.time", return_value=100):
                self.assertFalse(scope.ready())
                self.assertEqual(scope.next_ready_at(), 110)
                self.assertEqual(scope.pending(), 1)
                self.assertIsNone(scope.select_task(self.run_a, now=100))
            with patch("fl_curiosity.fiverr.internals.scope.time.time", return_value=110):
                self.assertTrue(scope.ready())
                self.assertEqual(scope.next_ready_at(), 110)
                self.assertIsNotNone(scope.select_task(self.run_a, now=110))
        self.assertEqual(self.store.db.total_changes, changes)

    def test_scheduling_running_owner_remains_ready_without_an_early_claim(self):
        scope = CategoryScope(self.store, [CATEGORY_A], self.collection_id)
        self.store.scope = scope
        task = self.store.claim(self.run_a, "active", now=100)
        changes = self.store.db.total_changes
        with patch("fl_curiosity.fiverr.internals.scope.time.time", return_value=110):
            self.assertTrue(scope.ready())
            self.assertIsNone(scope.next_ready_at())
            self.assertIsNone(scope.select_task(self.run_a, now=110))
            self.assertIsNone(self.store.claim(self.run_a, "early", now=110))
        self.assertEqual(
            self.store.db.execute(
                "SELECT owner,attempts FROM tasks WHERE id=?", (task["id"],)
            ).fetchone()[:],
            ("active", 1),
        )
        self.assertEqual(self.store.db.total_changes, changes)

    def test_scheduling_unknown_blocked_is_not_ready_despite_unrelated_pending(self):
        scope = CategoryScope(self.store, [CATEGORY_A], self.collection_id)
        with self.store.db:
            self.store.db.execute(
                "UPDATE tasks SET status='blocked',error=? WHERE run_id=?",
                ("Hub lease acquisition outcome unknown", self.run_a),
            )
        changes = self.store.db.total_changes
        self.assertFalse(scope.ready())
        self.assertIsNone(scope.next_ready_at())
        self.assertEqual(scope.pending(), 0)
        self.assertEqual(
            self.store.db.execute(
                "SELECT error FROM tasks WHERE run_id=?", (self.run_a,)
            ).fetchone()[0],
            "Hub lease acquisition outcome unknown",
        )
        self.assertEqual(self.store.db.total_changes, changes)

    def test_scheduling_next_deadline_ignores_unrelated_earlier_tasks(self):
        earlier = self.add_task(self.run_a, GIG)
        scope = CategoryScope(self.store, [CATEGORY_A], self.collection_id)
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET ready_at=180 WHERE run_id=?", (self.run_a,))
            self.store.db.execute("UPDATE tasks SET ready_at=140 WHERE id=?", (earlier,))
        with patch("fl_curiosity.fiverr.internals.scope.time.time", return_value=100):
            self.assertFalse(scope.ready())
            self.assertEqual(scope.next_ready_at(), 140)
        with patch("fl_curiosity.fiverr.internals.scope.time.time", return_value=145):
            self.assertTrue(scope.ready())
            self.assertEqual(scope.next_ready_at(), 140)
            self.assertEqual(scope.select_task(self.run_a, now=145), earlier)

    def test_observation_membership_over_a_thousand_ids_uses_collection_and_exact_tasks(self):
        with self.store.db:
            self.store.db.executemany(
                "INSERT INTO tasks(run_id,url,kind) VALUES(?,?,'detail')",
                (
                    (self.run_a, f"https://www.fiverr.com/editor/item-{index}")
                    for index in range(1205)
                ),
            )
        task_ids = [
            row[0]
            for row in self.store.db.execute(
                "SELECT id FROM tasks WHERE run_id=? AND kind='detail' ORDER BY id", (self.run_a,)
            )
        ]
        scope = CategoryScope(self.store, [CATEGORY_A], self.collection_id)
        excluded = self.add_task(self.run_b, OTHER)
        with self.store.db:
            self.store.db.executemany(
                "INSERT INTO details.observations VALUES(?,?,?)",
                (
                    (
                        f"observation-{task_id}",
                        self.collection_id,
                        json.dumps({"queue_task_id": task_id}),
                    )
                    for task_id in task_ids
                ),
            )
            self.store.db.executemany(
                "INSERT INTO details.observations VALUES(?,?,?)",
                (
                    ("other-collection", "different", json.dumps({"queue_task_id": task_ids[0]})),
                    ("other-task", self.collection_id, json.dumps({"queue_task_id": excluded})),
                    (
                        "string-id",
                        self.collection_id,
                        json.dumps({"queue_task_id": str(task_ids[0])}),
                    ),
                ),
            )
        self.assertEqual(
            scope.observation_ids(), [f"observation-{task_id}" for task_id in task_ids]
        )


if __name__ == "__main__":
    unittest.main()
