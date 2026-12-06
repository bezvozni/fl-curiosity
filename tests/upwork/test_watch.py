"""Global discovery/detail priorities, durable IP pacing and task failure isolation."""

import json
import html
from copy import deepcopy
from pathlib import Path
import tempfile
import threading
import time
import subprocess
import sys
import unittest

from fl_curiosity.tests.paths import REPO_ROOT, STATE_TESTS
from fl_curiosity.model import Page, Record, Request
from fl_curiosity.runner import Acquisition, save_task
from fl_curiosity.store import Store
from fl_curiosity.tests.fake import site
from fl_curiosity.gateway import HTTPFailure
from fl_curiosity.upwork.watch import SOURCE, Watch, partition_sources, run_watch


class WatchTests(unittest.TestCase):
    def test_unknown_paid_detail_is_retried_when_due(self):
        # ADR-0007: a CAPTCHA that may have been paid is retried; there is no quarantine.
        for reason in (
            "Solver failed: SolverUnsettled",
            "Solver failed: SolverAttemptUnresolved",
            "Hub lease acquisition outcome unknown",
        ):
            with self.subTest(reason=reason):
                watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
                self.head(watch, ["~01"], next_page=False)
                role, task = watch.choose(1)
                self.assertEqual("detail", role)
                self.store.fail(task, reason)
                with self.store.db:
                    self.store.db.execute("UPDATE tasks SET ready_at=0 WHERE id=?", (task["id"],))
                restarted = Watch(self.store, json.loads(json.dumps(watch.state)))
                self.assertFalse(restarted.fatal)
                retried = restarted.candidate(task["run_id"], "retry", "detail")
                self.assertEqual(task["id"], retried["id"])
                self.assertEqual(2, retried["attempts"])
                self.store.release("retry")
                with self.store.db:
                    self.store.db.execute("DELETE FROM responses")
                    self.store.db.execute("DELETE FROM observations")
                    self.store.db.execute("DELETE FROM tasks")
                    self.store.db.execute("DELETE FROM records")
                    self.store.db.execute("DELETE FROM runs")

    def test_pre_submit_refusals_defer_without_losing_error_source_or_attempts(self):
        from unittest.mock import patch

        reasons = (
            "Solver failed: SolverAdmissionBlocked",
            "Solver failed: SolverSubmissionWindowTooShort",
        )
        now = [1000.0]
        for index, reason in enumerate(reasons):
            with self.subTest(reason=reason), patch("fl_curiosity.store.time.time", lambda: now[0]):
                watch = Watch(self.store, clock=lambda: now[0])
                self.head(watch, [f"~0{index + 1}"], next_page=False)
                role, task = watch.choose(1)
                with self.store.db:
                    self.store.db.execute("UPDATE tasks SET attempts=4 WHERE id=?", (task["id"],))
                failed = Acquisition()
                failed.error = HTTPFailure(
                    reason,
                    body=b"original challenge response",
                    status_code=403,
                )
                watch.accept(role, task, failed)
                self.assertFalse(watch.fatal)
                saved = dict(
                    self.store.db.execute(
                        "SELECT * FROM tasks WHERE id=?", (task["id"],)
                    ).fetchone()
                )
                self.assertEqual("pending", saved["status"])
                self.assertEqual(reason, saved["error"])
                self.assertEqual(4, saved["attempts"])
                self.assertGreaterEqual(saved["ready_at"], now[0] + 60)
                response = tuple(
                    self.store.db.execute(
                        "SELECT * FROM responses WHERE task_id=?", (task["id"],)
                    ).fetchone()
                )
                self.assertEqual(b"original challenge response", response[-1])
                resumed = Watch(
                    self.store, json.loads(json.dumps(watch.state)), clock=lambda: now[0]
                )
                self.assertFalse(resumed.fatal)
                self.assertIsNone(resumed.choose(1))
                self.assertEqual(
                    saved,
                    dict(
                        self.store.db.execute(
                            "SELECT * FROM tasks WHERE id=?", (task["id"],)
                        ).fetchone()
                    ),
                )
                now[0] = saved["ready_at"]
                selected = resumed.choose(1)
                self.assertIsNotNone(selected)
                retried = selected[1]
                self.assertEqual(task["id"], retried["id"])
                self.assertEqual(5, retried["attempts"])
                self.assertEqual(reason, retried["error"])
                self.assertEqual(saved["ready_at"], retried["ready_at"])
                self.assertEqual(
                    response,
                    tuple(
                        self.store.db.execute(
                            "SELECT * FROM responses WHERE task_id=?", (task["id"],)
                        ).fetchone()
                    ),
                )

    def test_saved_target_network_failure_does_not_poison_detail_restart(self):

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        self.assertEqual(role, "detail")
        self.store.fail(task, "Browser challenge")
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET status='failed' WHERE id=?", (task["id"],))
        resumed = Watch(self.store, watch.state, minimum_poll=0, maximum_poll=0)
        self.assertFalse(resumed.fatal)

    def test_crash_after_saved_transient_detail_failure_recovers_claim_without_reset(self):
        from unittest.mock import patch
        from fl_curiosity.upwork import parser

        now = [1000.0]
        cases = (
            ("HTTP 403", 403, True, True),
            ("Browser challenge", 0, False, False),
            ("HTTP 503", 503, False, False),
        )
        for index, (message, status, blocked, permanent) in enumerate(cases):
            with (
                self.subTest(message=message),
                patch("fl_curiosity.store.time.time", lambda: now[0]),
            ):
                watch = Watch(self.store, minimum_poll=0, maximum_poll=0, clock=lambda: now[0])
                self.head(watch, [f"~0{index + 1}"], next_page=False)
                role, task = watch.choose(1)
                with self.store.db:
                    self.store.db.execute("UPDATE tasks SET attempts=3 WHERE id=?", (task["id"],))
                task = dict(
                    self.store.db.execute(
                        "SELECT * FROM tasks WHERE id=?", (task["id"],)
                    ).fetchone()
                )
                failed = Acquisition()
                failed.error = HTTPFailure(
                    message,
                    body=b"retained failure",
                    status_code=status,
                )
                # Simulate a crash after the queue commits, before Watch.accept requeues.
                self.assertFalse(save_task(self.store, parser, task, failed))
                saved = dict(
                    self.store.db.execute(
                        "SELECT * FROM tasks WHERE id=?", (task["id"],)
                    ).fetchone()
                )
                resumed = Watch(
                    self.store, watch.state, minimum_poll=0, maximum_poll=0, clock=lambda: now[0]
                )
                self.assertFalse(resumed.fatal)
                self.assertIsNone(resumed.choose(1))
                before_due = dict(
                    self.store.db.execute(
                        "SELECT * FROM tasks WHERE id=?", (task["id"],)
                    ).fetchone()
                )
                self.assertEqual(saved, before_due)
                now[0] = saved["ready_at"]
                selected = resumed.choose(1)
                self.assertIsNotNone(selected)
                self.assertEqual("detail", selected[0])
                claimed = selected[1]
                self.assertEqual(task["id"], claimed["id"])
                self.assertEqual(4, claimed["attempts"])
                self.assertEqual(message, claimed["error"])
                self.assertEqual(saved["ready_at"], claimed["ready_at"])
                self.assertEqual(
                    b"retained failure",
                    self.store.db.execute(
                        "SELECT body FROM responses WHERE task_id=?", (task["id"],)
                    ).fetchone()[0],
                )
                successful = Acquisition()
                successful.body, successful.status = b"detail", 200
                successful.page = Page(
                    [Record(f"~0{index + 1}", "job", "Job", task["url"], "Detail")], []
                )
                resumed.accept("detail", claimed, successful)

    def test_saved_head_failure_starts_a_fresh_head_after_restart(self):
        from unittest.mock import patch
        from fl_curiosity.upwork import parser

        now = [1000.0]
        with patch("fl_curiosity.store.time.time", lambda: now[0]):
            watch = Watch(self.store, minimum_poll=0, maximum_poll=0, clock=lambda: now[0])
            _, task = watch.choose(0)
            with self.store.db:
                self.store.db.execute("UPDATE tasks SET attempts=3 WHERE id=?", (task["id"],))
            task = dict(
                self.store.db.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
            )
            failed = Acquisition()
            failed.error = HTTPFailure("HTTP 503", status_code=503)
            self.assertFalse(save_task(self.store, parser, task, failed))
            ready_at = self.store.db.execute(
                "SELECT ready_at FROM tasks WHERE id=?", (task["id"],)
            ).fetchone()[0]
            resumed = Watch(
                self.store, watch.state, minimum_poll=0, maximum_poll=0, clock=lambda: now[0]
            )
            self.assertFalse(resumed.fatal)
            self.assertGreaterEqual(ready_at, now[0] + 60)
            # A failed head page is not waited for: the next poll is a new head run.
            self.assertIsNone(resumed.state["head_run"])
            self.assertIsNone(resumed.choose(0))
            now[0] = resumed.state["head_due"]
            role, claimed = resumed.choose(0)
            self.assertEqual("head", role)
            self.assertNotEqual(task["id"], claimed["id"])
            self.assertEqual(1, claimed["attempts"])

    def test_saved_nontransient_head_failures_stay_isolated_without_original_retry(self):
        for message in (
            "HTTP 403",
            "HTTP 5000",
            "HTTP 503 private diagnostics",
            "External endpoint required for solver",
        ):
            with self.subTest(message=message):
                watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
                _, task = watch.choose(0)
                self.store.fail(task, message)
                restarted = Watch(self.store, watch.state)
                self.assertFalse(restarted.fatal)
                self.assertIsNone(restarted.state["head_run"])
                self.assertIsNone(restarted.choose(0))
                self.assertIsNone(restarted.candidate(task["run_id"], "never-retry"))
                saved = self.store.db.execute(
                    "SELECT status,error,attempts FROM tasks WHERE id=?", (task["id"],)
                ).fetchone()
                self.assertEqual(("pending", message, 1), tuple(saved))

    def setUp(self):
        root = STATE_TESTS
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "orders.sqlite")
        self.addCleanup(self.store.close)

    def head(self, watch, ids, *, metadata=None, next_page=True, published_at=None):
        role, task = watch.choose(0)
        acquired = Acquisition()
        acquired.body, acquired.status = b"retained original source", 200
        records = [
            Record(i, "job", "Job", "https://www.upwork.com/jobs/" + i, "Brief") for i in ids
        ]
        for record in records:
            record.published_at = published_at
        if records and metadata:
            records[0].data["search_page"] = metadata
        acquired.page = Page(
            records, [Request(SOURCE.replace("page=1", "page=2"))] if next_page else []
        )
        watch.accept(role, task, acquired)
        return task

    def legacy_partition(self, watch, number, *, has_next=True, body=None):
        source = SOURCE.replace("&page=1", f"&category2_uid={number}&page=1")
        watch.backfill(source)
        partition = watch.state["partitions"][source]
        task = self.store.claim(partition["run"], "legacy")
        identity = f"~0{number}"
        next_url = source.replace("page=1", "page=2")
        if body is None:
            markup = (
                f'<main><article><h2><a href="/jobs/{identity}">Job</a></h2>'
                '<p data-test="job-description">Brief</p></article></main>'
            )
            if has_next:
                markup += f'<a data-test="next-page" href="{html.escape(next_url)}"></a>'
            body = markup.encode()
        page = Page(
            [Record(identity, "job", "Job", "https://www.upwork.com/jobs/" + identity, "Brief")], []
        )
        self.store.finish(task, page, body, follow=False)
        self.store.summary(partition["run"])
        partition.update(status="exhausted", pages=1, reported_total=20, capped=True)
        watch.state.pop("pagination_revision", None)
        return source, task, body

    def test_legacy_exhausted_partition_recovers_next_page_once_without_changing_source(self):
        watch = Watch(self.store)
        source, original, body = self.legacy_partition(watch, 1)
        legacy = deepcopy(watch.state)
        old_task = dict(
            self.store.db.execute("SELECT * FROM tasks WHERE id=?", (original["id"],)).fetchone()
        )
        old_response = tuple(
            self.store.db.execute(
                "SELECT * FROM responses WHERE task_id=?", (original["id"],)
            ).fetchone()
        )
        old_observations = list(
            self.store.db.execute("SELECT * FROM observations WHERE task_id=?", (original["id"],))
        )
        resumed = Watch(self.store, deepcopy(legacy))
        self.assertEqual("pending", resumed.state["partitions"][source]["status"])
        self.assertEqual(1, resumed.state["pagination_revision"])
        following = dict(
            self.store.db.execute(
                "SELECT * FROM tasks WHERE run_id=? AND id!=?", (original["run_id"], original["id"])
            ).fetchone()
        )
        self.assertEqual(source.replace("page=1", "page=2"), following["url"])
        self.assertEqual("listing", following["kind"])
        # Reopen the old JSON after the SQL transaction committed but before checkpoint publication.
        repeated = Watch(self.store, deepcopy(legacy))
        self.assertEqual(
            2,
            self.store.db.execute(
                "SELECT count(*) FROM tasks WHERE run_id=?", (original["run_id"],)
            ).fetchone()[0],
        )
        self.assertEqual(
            following,
            dict(
                self.store.db.execute(
                    "SELECT * FROM tasks WHERE id=?", (following["id"],)
                ).fetchone()
            ),
        )
        claimed = repeated.candidate(original["run_id"], "restored")
        self.assertEqual(following["id"], claimed["id"])
        self.assertEqual(following["url"], claimed["url"])
        self.assertEqual(1, claimed["attempts"])
        self.assertEqual(
            old_task,
            dict(
                self.store.db.execute(
                    "SELECT * FROM tasks WHERE id=?", (original["id"],)
                ).fetchone()
            ),
        )
        self.assertEqual(
            old_response,
            tuple(
                self.store.db.execute(
                    "SELECT * FROM responses WHERE task_id=?", (original["id"],)
                ).fetchone()
            ),
        )
        self.assertEqual(
            old_observations,
            list(
                self.store.db.execute(
                    "SELECT * FROM observations WHERE task_id=?", (original["id"],)
                )
            ),
        )
        self.assertEqual(body, old_response[-1])

    def test_legacy_last_page_and_partitioned_parent_do_not_reopen(self):
        watch = Watch(self.store)
        last_source, last, _ = self.legacy_partition(watch, 1, has_next=False)
        parent_source, parent, _ = self.legacy_partition(watch, 2)
        watch.state["partitions"][parent_source]["status"] = "partitioned"
        resumed = Watch(self.store, watch.state)
        self.assertEqual(1, resumed.state["pagination_revision"])
        self.assertEqual("exhausted", resumed.state["partitions"][last_source]["status"])
        self.assertEqual("partitioned", resumed.state["partitions"][parent_source]["status"])
        for task in (last, parent):
            self.assertEqual(
                1,
                self.store.db.execute(
                    "SELECT count(*) FROM tasks WHERE run_id=?", (task["run_id"],)
                ).fetchone()[0],
            )

    def test_legacy_pagination_bad_hash_or_parse_rolls_back_whole_batch(self):
        from fl_curiosity.model import ParseError
        from unittest.mock import patch

        for failure in ("hash", "parse"):
            store = Store(Path(self.tmp.name) / (failure + ".sqlite"))
            self.addCleanup(store.close)
            with self.subTest(failure=failure), patch.object(self, "store", store):
                watch = Watch(self.store)
                first_source, first, _ = self.legacy_partition(watch, 1 if failure == "hash" else 3)
                second_source, second, _ = self.legacy_partition(
                    watch,
                    2 if failure == "hash" else 4,
                    body=b"unknown source" if failure == "parse" else None,
                )
                if failure == "hash":
                    with self.store.db:
                        self.store.db.execute(
                            "UPDATE responses SET sha256=? WHERE task_id=?",
                            ("0" * 64, second["id"]),
                        )
                state = deepcopy(watch.state)
                with self.assertRaises((ValueError, ParseError)):
                    Watch(self.store, state)
                self.assertNotIn("pagination_revision", state)
                for task, source in ((first, first_source), (second, second_source)):
                    self.assertEqual(
                        1,
                        self.store.db.execute(
                            "SELECT count(*) FROM tasks WHERE run_id=?", (task["run_id"],)
                        ).fetchone()[0],
                    )
                    self.assertEqual("exhausted", state["partitions"][source]["status"])

    def test_legacy_pagination_recovers_without_replaying_unknown_head(self):
        watch = Watch(self.store)
        source, original, _ = self.legacy_partition(watch, 1)
        _, unknown = watch.choose(0)
        self.store.fail(unknown, "Solver failed: SolverUnsettled")
        before = self.store.db.execute(
            "SELECT count(*) FROM tasks WHERE kind='listing'"
        ).fetchone()[0]
        resumed = Watch(self.store, watch.state)
        self.assertFalse(resumed.fatal)
        self.assertIn("pagination_revision", resumed.state)
        self.assertEqual("pending", resumed.state["partitions"][source]["status"])
        self.assertIsNone(resumed.candidate(unknown["run_id"], "never-retry"))
        self.assertEqual(
            before + 1,
            self.store.db.execute("SELECT count(*) FROM tasks WHERE kind='listing'").fetchone()[0],
        )

    def test_head_commit_immediately_seeds_details_before_background(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01", "~02"])
        role, task = watch.choose(1)
        self.assertEqual("detail", role)
        self.assertEqual(2, self.store.db.execute("SELECT count(*) FROM records").fetchone()[0])
        self.assertTrue(watch.state["partitions"])
        self.assertEqual("head", watch.choose(0)[0])
        # A slow detail owns a separate task; it does not occupy the head lane.
        self.assertEqual(
            "running",
            self.store.db.execute("SELECT status FROM tasks WHERE id=?", (task["id"],)).fetchone()[
                0
            ],
        )

    def test_new_gap_preempts_old_sweep_without_changing_its_live_claim(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        self.head(watch, ["~02"])
        role, old = watch.choose(1)
        before = dict(
            self.store.db.execute("SELECT * FROM tasks WHERE id=?", (old["id"],)).fetchone()
        )
        middle_head = self.head(watch, ["~03"])
        newest_head = self.head(watch, ["~04"])
        newest = deepcopy(watch.state["sweep"])
        self.assertNotEqual(old["run_id"], newest["run"])
        self.assertEqual(["~03"], newest["boundary"])
        self.assertEqual(
            [["~02"], ["~01"]],
            [sweep["boundary"] for sweep in watch.state["deferred_sweeps"]],
        )
        self.assertEqual(
            before,
            dict(self.store.db.execute("SELECT * FROM tasks WHERE id=?", (old["id"],)).fetchone()),
        )
        for head in (middle_head, newest_head):
            self.assertEqual(
                1,
                self.store.db.execute(
                    "SELECT count(*) FROM runs WHERE scope=?", ("global_catchup:" + head["run_id"],)
                ).fetchone()[0],
            )
        overlap = Acquisition()
        overlap.body, overlap.status = b"old response", 200
        overlap.page = Page(
            [Record("~01", "job", "Job", "https://www.upwork.com/jobs/~01")],
            [Request(SOURCE.replace("page=1", "page=3"))],
        )
        watch.accept(role, old, overlap)
        self.assertEqual(newest, watch.state["sweep"])
        self.assertEqual(
            1,
            self.store.db.execute(
                "SELECT count(*) FROM tasks WHERE run_id=?", (old["run_id"],)
            ).fetchone()[0],
        )
        self.assertEqual(
            b"old response",
            self.store.db.execute(
                "SELECT body FROM responses WHERE task_id=?", (old["id"],)
            ).fetchone()[0],
        )
        self.assertEqual(newest["run"], watch.choose(1)[1]["run_id"])

    def test_old_sweep_response_uses_its_own_boundary_and_keeps_continuation(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        self.head(watch, ["~02"])
        role, old = watch.choose(1)
        self.head(watch, ["~03"])
        newest_run = watch.state["sweep"]["run"]
        self.assertNotEqual(old["run_id"], newest_run)
        page = Acquisition()
        page.body, page.status = b"older independent response", 200
        page.page = Page(
            [Record("~02", "job", "Job", "https://www.upwork.com/jobs/~02")],
            [Request(SOURCE.replace("page=1", "page=3"))],
        )
        watch.accept(role, old, page)
        continuation = self.store.db.execute(
            "SELECT * FROM tasks WHERE run_id=? AND url=?",
            (old["run_id"], SOURCE.replace("page=1", "page=3")),
        ).fetchone()
        self.assertIsNotNone(continuation)
        self.assertEqual("pending", continuation["status"])
        role, newest = watch.choose(1)
        self.assertEqual(newest_run, newest["run_id"])
        watch.accept(role, newest, page)
        self.assertEqual(old["run_id"], watch.state["sweep"]["run"])
        self.assertEqual(continuation["id"], watch.choose(1)[1]["id"])

    def test_gap_head_commit_recovery_keeps_old_claim_and_reuses_completed_new_scope(self):
        from fl_curiosity.upwork import parser

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        self.head(watch, ["~02"])
        _, old = watch.choose(1)
        before = dict(
            self.store.db.execute("SELECT * FROM tasks WHERE id=?", (old["id"],)).fetchone()
        )
        _, head = watch.choose(0)
        checkpoint = deepcopy(watch.state)
        body = (
            '<main><article><a href="/jobs/~03">Job</a></article></main>'
            '<a data-test="next-page" href="'
            + html.escape(SOURCE.replace("page=1", "page=2"))
            + '"></a>'
        ).encode()
        acquired = Acquisition()
        acquired.body, acquired.status = body, 200
        acquired.page = parser.parse(body, SOURCE, "listing")
        self.assertTrue(
            save_task(self.store, parser, head, acquired, followup_policy=lambda *_: [])
        )
        resumed = Watch(self.store, deepcopy(checkpoint), minimum_poll=0, maximum_poll=0)
        newest = resumed.state["sweep"]
        self.assertNotEqual(old["run_id"], newest["run"])
        self.assertEqual(["~02"], newest["boundary"])
        repeated = Watch(self.store, deepcopy(checkpoint), minimum_poll=0, maximum_poll=0)
        self.assertEqual(newest, repeated.state["sweep"])
        self.assertEqual(
            1,
            self.store.db.execute(
                "SELECT count(*) FROM runs WHERE scope=?", ("global_catchup:" + head["run_id"],)
            ).fetchone()[0],
        )
        role, task = resumed.choose(1)
        complete = Acquisition()
        complete.body, complete.status = b"overlap", 200
        complete.page = Page([Record("~02", "job", "Job", "https://www.upwork.com/jobs/~02")], [])
        resumed.accept(role, task, complete)
        after_commit = Watch(self.store, deepcopy(checkpoint), minimum_poll=0, maximum_poll=0)
        self.assertEqual(old["run_id"], after_commit.state["sweep"]["run"])
        self.assertEqual(
            "done",
            self.store.db.execute("SELECT status FROM tasks WHERE id=?", (task["id"],)).fetchone()[
                0
            ],
        )
        self.assertEqual(
            before,
            dict(self.store.db.execute("SELECT * FROM tasks WHERE id=?", (old["id"],)).fetchone()),
        )

    def test_deferred_sweep_failure_recovery_keeps_new_sweep_and_storage_fatal(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        self.head(watch, ["~02"])
        _, old = watch.choose(1)
        self.head(watch, ["~03"])
        newest = deepcopy(watch.state["sweep"])
        self.assertNotEqual(old["run_id"], newest["run"])
        self.store.fail(old, "HTTP 403")
        restarted = Watch(self.store, deepcopy(watch.state), minimum_poll=0, maximum_poll=0)
        self.assertFalse(restarted.fatal)
        self.assertEqual(newest, restarted.state["sweep"])
        # The failed sweep page waits for its retry pause instead of being dropped.
        self.assertEqual(
            [old["run_id"]], [sweep["run"] for sweep in restarted.state["deferred_sweeps"]]
        )
        self.head(restarted, ["~04"])
        new = self.store.claim(newest["run"], "storage-case")
        self.store.fail(new, "IntegrityError")
        self.assertEqual(
            "pending",
            self.store.db.execute("SELECT status FROM tasks WHERE id=?", (new["id"],)).fetchone()[
                0
            ],
        )
        self.assertTrue(Watch(self.store, deepcopy(restarted.state)).fatal)

    def test_ready_old_sweep_can_continue_while_new_gap_waits_for_its_due_time(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        self.head(watch, ["~02"])
        old = deepcopy(watch.state["sweep"])
        self.head(watch, ["~03"])
        newest = deepcopy(watch.state["sweep"])
        with self.store.db:
            self.store.db.execute(
                "UPDATE tasks SET ready_at=? WHERE run_id=?", (time.time() + 3600, newest["run"])
            )
        role, task = watch.choose(1)
        self.assertEqual("catchup", role)
        self.assertEqual(old["run"], task["run_id"])
        self.assertEqual(newest, watch.state["sweep"])

    def test_subsequent_sweep_reads_overlap_then_stops(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        self.head(watch, ["~02"])
        role, task = watch.choose(1)
        self.assertEqual("catchup", role)
        result = Acquisition()
        result.body = b"overlap"
        result.status = 200
        result.page = Page(
            [Record("~01", "job", "Job", "https://www.upwork.com/jobs/~01", "Brief")],
            [Request(SOURCE.replace("page=1", "page=3"))],
        )
        watch.accept(role, task, result)
        self.assertIsNone(watch.state["sweep"])

    def test_overlapping_head_window_needs_no_catchup_page(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, [f"~0{index}" for index in range(10)])
        self.head(watch, ["~010", "~011", "~012"] + [f"~0{index}" for index in range(7)])
        self.assertIsNone(watch.state["sweep"])
        self.assertEqual(
            0,
            self.store.db.execute(
                "SELECT count(*) FROM runs WHERE scope='global_catchup' OR scope LIKE 'global_catchup:%'"
            ).fetchone()[0],
        )

    def test_poll_targets_sixty_percent_of_declared_page_and_smooths_slowdown(self):
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        watch.state["poll_interval"] = 60
        self.head(
            watch,
            [f"~{index:03}" for index in range(20)],
            metadata={"per_page": 20},
            next_page=False,
        )
        now[0] += 60
        self.head(
            watch,
            [f"~{index:03}" for index in range(18, 38)],
            metadata={"per_page": 20},
            next_page=False,
        )
        self.assertAlmostEqual(0.3, watch.state["head_arrival_rate_per_second"])
        self.assertAlmostEqual(40, watch.state["poll_interval"])
        now[0] += 40
        self.head(
            watch,
            [f"~{index:03}" for index in range(20, 40)],
            metadata={"per_page": 20},
            next_page=False,
        )
        self.assertAlmostEqual(0.175, watch.state["head_arrival_rate_per_second"])
        self.assertAlmostEqual(50, watch.state["poll_interval"])

    def test_empty_arrival_grows_pause_by_at_most_quarter_to_maximum(self):
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        self.head(watch, ["~01"], next_page=False)
        for _ in range(10):
            previous = watch.state["poll_interval"]
            now[0] += previous
            self.head(watch, ["~01"], next_page=False)
            self.assertGreaterEqual(watch.state["poll_interval"], previous)
            self.assertLessEqual(watch.state["poll_interval"], previous * 1.25)
            self.assertLessEqual(watch.state["poll_interval"], 60)
        self.assertEqual(60, watch.state["poll_interval"])
        self.assertEqual(0, watch.state["head_arrival_rate_per_second"])

    def test_full_window_replacement_keeps_rate_lower_bound_and_halves_pause(self):
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        watch.state["poll_interval"] = 60
        self.head(watch, [f"~{index:03}" for index in range(10)])
        now[0] += 60
        self.head(watch, [f"~{index:03}" for index in range(10, 20)])
        self.assertIsNotNone(watch.state["sweep"])
        self.assertGreaterEqual(watch.state["head_arrival_rate_per_second"], 10 / 60)
        self.assertLessEqual(watch.state["poll_interval"], 30)
        now[0] += watch.state["poll_interval"]
        self.head(watch, [f"~{index:03}" for index in range(20, 30)])
        self.assertGreaterEqual(watch.state["head_arrival_rate_per_second"], 10 / 30)
        self.assertEqual(15, watch.state["poll_interval"])

    def test_rate_uses_head_arrivals_even_when_ids_already_exist_in_database(self):
        run = self.store.start("upwork", SOURCE, fresh=True)
        seed = self.store.claim(run, "known")
        records = [
            Record(f"~{index:03}", "job", "Job", f"https://www.upwork.com/jobs/~{index:03}")
            for index in range(10, 20)
        ]
        self.store.finish(seed, Page(records, []), b"previously observed")
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        watch.state["poll_interval"] = 60
        self.head(watch, [f"~{index:03}" for index in range(10)], next_page=False)
        now[0] += 60
        self.head(watch, [f"~{index:03}" for index in range(9, 19)], next_page=False)
        self.assertEqual(0, watch.state["new_jobs_last_head"])
        self.assertAlmostEqual(0.15, watch.state["head_arrival_rate_per_second"])
        self.assertAlmostEqual(40, watch.state["poll_interval"])

    def test_arrival_statistics_survive_restart_without_new_public_fields(self):
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        watch.state["poll_interval"] = 60
        self.head(watch, [f"~{index:03}" for index in range(10)], next_page=False)
        now[0] += 60
        ids = [f"~{index:03}" for index in range(9, 19)]
        self.head(watch, ids, next_page=False)
        saved = json.loads(json.dumps(watch.state))
        resumed = Watch(self.store, saved, clock=lambda: now[0])
        self.assertAlmostEqual(0.15, resumed.state["head_arrival_rate_per_second"])
        now[0] += resumed.state["poll_interval"]
        self.head(resumed, ids, next_page=False)
        self.assertAlmostEqual(0.075, resumed.state["head_arrival_rate_per_second"])
        self.assertAlmostEqual(50, resumed.state["poll_interval"])
        self.assertNotIn("head_arrival_rate_per_second", resumed.result())

    def test_current_head_request_duration_reduces_following_pause(self):
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        watch.state["poll_interval"] = 60
        self.head(watch, [f"~{index:03}" for index in range(10)], next_page=False)
        now[0] += 60
        role, task = watch.choose(0)
        now[0] += 30
        result = Acquisition()
        result.body, result.status = b"slow head", 200
        result.page = Page(
            [
                Record(f"~{index:03}", "job", "Job", f"https://www.upwork.com/jobs/~{index:03}")
                for index in range(9, 19)
            ],
            [],
        )
        watch.accept(role, task, result)
        self.assertAlmostEqual(0.1, watch.state["head_arrival_rate_per_second"])
        self.assertAlmostEqual(30, watch.state["poll_interval"])
        self.assertAlmostEqual(now[0] + 30, watch.state["head_due"])

    def test_failed_head_does_not_count_as_zero_arrivals(self):
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        watch.state["poll_interval"] = 60
        self.head(watch, [f"~{index:03}" for index in range(10)], next_page=False)
        now[0] += 60
        self.head(watch, [f"~{index:03}" for index in range(9, 19)], next_page=False)
        measured = {
            key: watch.state[key]
            for key in (
                "last_head_at",
                "last_head_ids",
                "head_arrival_rate_per_second",
                "poll_interval",
            )
        }
        now[0] += watch.state["poll_interval"]
        role, task = watch.choose(0)
        failed = Acquisition()
        failed.error = HTTPFailure("HTTP 503", status_code=503)
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        self.assertEqual(measured, {key: watch.state[key] for key in measured})

    def test_poll_adapts_to_new_ids_and_latency_uses_explicit_publication_only(self):
        import time
        from datetime import datetime, timezone

        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        published = datetime.fromtimestamp(now[0] - 30, timezone.utc).isoformat()
        self.head(watch, ["~01"], next_page=False, published_at=published)
        self.assertAlmostEqual(30, watch.result()["max_publication_to_detection_seconds"], places=3)
        self.assertEqual(15, watch.state["poll_interval"])
        now[0] += 16
        self.head(watch, ["~01"], next_page=False, published_at=published)
        self.assertGreater(watch.state["poll_interval"], 15)
        self.assertIsNone(watch.result()["max_publication_to_detection_seconds"])
        now[0] += 60
        self.head(watch, ["~02"], next_page=False)
        self.assertGreater(watch.state["poll_interval"], 15)
        self.assertEqual(0, watch.result()["publication_lag_samples"])

    def test_capped_routes_split_only_observed_categories_subcategories_and_facets(self):
        info = dict(
            categories=[dict(value="12", children=[dict(value="34")])],
            split_options=dict(t=["0", "1"], contractor_tier=["1", "2", "3"]),
        )
        category = partition_sources(SOURCE, info)[0]
        child = partition_sources(category, info)[0]
        types = partition_sources(child, info)
        tiers = partition_sources(types[0], info)
        self.assertIn("category2_uid=12", category)
        self.assertIn("subcategory2_uid=34", child)
        self.assertEqual(2, len(types))
        self.assertEqual(3, len(tiers))
        hires = partition_sources(tiers[0], info)
        self.assertEqual(3, len(hires))
        self.assertIn("client_hires=1-9", hires[1])
        self.assertEqual([], partition_sources(hires[0], info))

    def test_saved_capped_partition_is_split_further_after_restart(self):
        from fl_curiosity.tests.upwork.test_v2 import search_body

        watch = Watch(self.store)
        source = SOURCE + "&subcategory2_uid=34&t=0&contractor_tier=1"
        watch.backfill(source)
        partition = watch.state["partitions"][source]
        task = self.store.claim(partition["run"], "legacy")
        query = dict(subcategory2_uid="34", t="0", contractor_tier="1")
        body = search_body(["~01"], total=10000, query=query)
        page = Page([Record("~01", "job", "Job", "https://www.upwork.com/jobs/~01", "Brief")], [])
        self.store.finish(task, page, body, follow=False)
        partition.update(status="exhausted", pages=1, reported_total=10000, capped=True)
        restarted = Watch(self.store, deepcopy(watch.state))
        resumed = restarted.state["partitions"][source]
        self.assertEqual("partitioned", resumed["status"])
        self.assertFalse(resumed["capped"])
        hires = [key for key in restarted.state["partitions"] if "client_hires" in key]
        self.assertEqual(3, len(hires))

    def test_listing_capped_below_five_hundred_pages_is_split(self):
        watch = Watch(self.store)
        source = SOURCE + "&category2_uid=12"
        watch.backfill(source)
        partition = watch.state["partitions"][source]
        metadata = dict(
            paging=dict(total=3000, offset=950, count=50),
            per_page=50,
            categories=[dict(value="12", children=[dict(value="34"), dict(value="56")])],
            split_options={},
        )
        with self.store.db:
            self.store.db.execute(
                "UPDATE tasks SET status='done' WHERE run_id=?", (partition["run"],)
            )
        watch.finish_partition(partition, source + "&page=20", metadata)
        self.assertEqual("partitioned", partition["status"])
        self.assertFalse(partition["capped"])
        children = [key for key in watch.state["partitions"] if "subcategory2_uid" in key]
        self.assertEqual(2, len(children))

    def test_unknown_paid_outcome_is_retried_and_allows_independent_head(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HTTPFailure(
            "Solver failed: SolverUnsettled",
            body=b"retained unknown challenge",
            status_code=403,
        )
        watch.accept(role, task, failed)
        calls = []

        class Transport:
            solves = 0

            def get(self, url):
                calls.append(url)
                return b'<main><article><a href="/jobs/~02">Job</a></article></main>', 200, url

            def close(self):
                pass

        result = run_watch(
            self.store, site(Transport()), state=watch.state, workers=2, max_requests=1
        )
        self.assertFalse(result["fatal"])
        self.assertEqual([SOURCE], calls)
        saved = self.store.db.execute(
            "SELECT t.status,t.error,t.attempts,r.body FROM tasks t "
            "JOIN responses r ON r.task_id=t.id WHERE t.id=?",
            (task["id"],),
        ).fetchone()
        # Retried later even though the CAPTCHA may have been paid (ADR-0007).
        self.assertEqual(
            ("pending", "Solver failed: SolverUnsettled", 1, b"retained unknown challenge"),
            tuple(saved),
        )

    def test_unknown_hub_acquisition_is_retried_and_other_detail_is_saved(self):
        watch = Watch(self.store)
        self.head(watch, ["~01", "~02"], next_page=False)
        watch.state["head_due"] = time.time() + 3600
        calls = []
        reason = "Hub lease acquisition outcome unknown"

        class Transport:
            solves = 0

            def get(self, url):
                calls.append(url)
                if len(calls) == 1:
                    raise HTTPFailure(reason)
                body = (
                    '<script type="application/ld+json">'
                    + json.dumps(
                        {
                            "@type": "JobPosting",
                            "url": url,
                            "title": "Job",
                            "description": "Full description",
                        }
                    )
                    + "</script>"
                )
                return body.encode(), 200, url

            def close(self):
                pass

        result = run_watch(
            self.store, site(Transport()), state=watch.state, workers=2, max_requests=2
        )
        self.assertFalse(result["fatal"])
        self.assertEqual(1, result["detailed_jobs"])
        self.assertEqual(2, len(set(calls)))
        failed = dict(
            self.store.db.execute(
                "SELECT * FROM tasks WHERE url=? AND kind='detail'", (calls[0],)
            ).fetchone()
        )
        # Retried later even though the lease outcome is unknown (ADR-0007).
        self.assertEqual(
            ("pending", reason, 1), (failed["status"], failed["error"], failed["attempts"])
        )
        self.assertIsNone(
            self.store.db.execute(
                "SELECT 1 FROM responses WHERE task_id=?", (failed["id"],)
            ).fetchone()
        )
        saved = json.loads(
            self.store.db.execute(
                "SELECT data_json FROM records WHERE url=?", (calls[1],)
            ).fetchone()[0]
        )
        self.assertEqual("detail", saved["capture_kind"])
        restarted = Watch(self.store, deepcopy(watch.state))
        self.assertFalse(restarted.fatal)
        self.assertIsNone(restarted.choose(1))
        self.assertIsNone(restarted.candidate(failed["run_id"], "never-retry", "detail"))
        self.assertEqual(
            failed,
            dict(
                self.store.db.execute("SELECT * FROM tasks WHERE id=?", (failed["id"],)).fetchone()
            ),
        )

    def test_failure_to_persist_task_error_propagates_instead_of_isolating(self):
        from unittest.mock import patch
        import sqlite3

        watch = Watch(self.store)
        role, task = watch.choose(0)
        failed = Acquisition()
        failed.error = HTTPFailure("Hub lease acquisition outcome unknown")
        with (
            patch.object(self.store, "fail", side_effect=sqlite3.OperationalError("write failed")),
            self.assertRaisesRegex(sqlite3.OperationalError, "write failed"),
        ):
            watch.accept(role, task, failed)
        saved = self.store.db.execute(
            "SELECT status,error FROM tasks WHERE id=?", (task["id"],)
        ).fetchone()
        self.assertEqual(("running", None), tuple(saved))

    def test_failed_page_commit_stops_and_remains_fatal_before_restart_admission(self):
        from unittest.mock import patch
        import sqlite3

        watch = Watch(self.store)
        role, task = watch.choose(0)
        acquired = Acquisition()
        acquired.body, acquired.status = b"original page", 200
        acquired.page = Page(
            [Record("~01", "job", "Job", "https://www.upwork.com/jobs/~01", "Brief")], []
        )
        with patch.object(
            self.store, "finish", side_effect=sqlite3.IntegrityError("controlled commit failure")
        ):
            watch.accept(role, task, acquired)
        self.assertTrue(watch.fatal)
        saved = self.store.db.execute(
            "SELECT status,error,attempts FROM tasks WHERE id=?", (task["id"],)
        ).fetchone()
        self.assertEqual(("pending", "IntegrityError", 1), tuple(saved))
        checkpoint = deepcopy(watch.state)
        self.assertTrue(Watch(self.store, checkpoint).fatal)
        calls = []
        result = run_watch(
            self.store, lambda: calls.append(True), state=checkpoint, workers=2, max_requests=1
        )
        self.assertTrue(result["fatal"])
        self.assertEqual([], calls)

    def test_unresolved_attempt_on_head_waits_and_opens_a_fresh_head(self):
        now = [time.time()]
        watch = Watch(self.store, minimum_poll=15, maximum_poll=60, clock=lambda: now[0])
        role, first = watch.choose(0)
        head = watch.state["head_run"]
        acquired = Acquisition()
        reason = "Solver failed: SolverAttemptUnresolved"
        acquired.error = HTTPFailure(reason, body=b"original challenge", status_code=403)
        watch.accept(role, first, acquired)
        self.assertFalse(watch.fatal)
        self.assertNotEqual(head, watch.state["head_run"])
        self.assertIsNone(watch.state["head_run"])
        saved = self.store.db.execute(
            "SELECT t.status,t.error,t.attempts,t.ready_at,r.body FROM tasks t "
            "JOIN responses r ON r.task_id=t.id WHERE t.id=?",
            (first["id"],),
        ).fetchone()
        self.assertEqual(
            ("pending", reason, 1, b"original challenge"), tuple(saved)[:3] + (saved[4],)
        )
        self.assertGreaterEqual(saved[3], now[0] + 60)
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET ready_at=0 WHERE id=?", (first["id"],))
        restarted = Watch(self.store, deepcopy(watch.state))
        self.assertEqual(first["id"], restarted.candidate(first["run_id"], "retry")["id"])

    def test_unresolved_detail_is_retried_while_independent_detail_is_claimed(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01", "~02"], next_page=False)
        role, first = watch.choose(1)
        acquired = Acquisition()
        reason = "Solver failed: SolverAttemptUnresolved"
        acquired.error = HTTPFailure(reason)
        watch.accept(role, first, acquired)
        self.assertFalse(watch.fatal)
        role, independent = watch.choose(1)
        self.assertEqual("detail", role)
        self.assertNotEqual(first["url"], independent["url"])
        self.assertEqual(
            ("pending", reason, 1),
            tuple(
                self.store.db.execute(
                    "SELECT status,error,attempts FROM tasks WHERE id=?", (first["id"],)
                ).fetchone()
            ),
        )

    def test_unresolved_backfill_page_is_retried_and_its_partition_stays_open(self):
        watch = Watch(self.store)
        sources = [SOURCE.replace("&page=1", f"&category2_uid={key}&page=1") for key in (1, 2)]
        for source in sources:
            watch.backfill(source)
        role, task = watch.choose(2)
        acquired = Acquisition()
        acquired.error = HTTPFailure("Solver failed: SolverAttemptUnresolved")
        watch.accept(role, task, acquired)
        self.assertFalse(watch.fatal)
        self.assertEqual("pending", watch.state["partitions"][sources[0]]["status"])
        self.assertEqual(
            "pending",
            self.store.db.execute("SELECT status FROM tasks WHERE id=?", (task["id"],)).fetchone()[
                0
            ],
        )
        self.assertEqual(sources[1], watch.choose(2)[1]["url"])

    def test_unresolved_catchup_page_is_retried_in_the_same_sweep(self):
        watch = Watch(self.store)
        watch.state["last_head_ids"] = ["~01"]
        followups = [Request(SOURCE.replace("page=1", "page=2"))]
        watch.start_catchup("first-head", ["~02"], followups)
        role, task = watch.choose(1)
        acquired = Acquisition()
        acquired.error = HTTPFailure("Solver failed: SolverAttemptUnresolved")
        watch.accept(role, task, acquired)
        self.assertFalse(watch.fatal)
        self.assertEqual(task["run_id"], watch.state["sweep"]["run"])

    def test_permanent_error_preserves_head_and_opens_delayed_independent_poll(self):
        now = [time.time()]
        watch = Watch(self.store, clock=lambda: now[0])
        role, first = watch.choose(0)
        checkpoint_before_failure = deepcopy(watch.state)
        reason = "HTTP 403"
        failed = Acquisition()
        failed.error = HTTPFailure(reason, body=b"original challenge", status_code=403)
        watch.accept(role, first, failed)
        self.assertFalse(watch.fatal)
        self.assertIsNone(watch.state["head_run"])
        self.assertIsNone(watch.choose(0))
        self.assertEqual(0, watch.state["head_cycles"])

        restarted = Watch(self.store, checkpoint_before_failure, clock=lambda: now[0])
        self.assertFalse(restarted.fatal)
        self.assertIsNone(restarted.choose(0))
        now[0] = restarted.state["head_due"]
        role, independent = restarted.choose(0)
        self.assertEqual("head", role)
        self.assertEqual(first["url"], independent["url"])
        self.assertNotEqual(first["id"], independent["id"])
        self.assertEqual(1, independent["attempts"])
        saved = self.store.db.execute(
            "SELECT t.status,t.error,t.attempts,r.body,r.status_code FROM tasks t "
            "JOIN responses r ON r.task_id=t.id WHERE t.id=?",
            (first["id"],),
        ).fetchone()
        self.assertEqual(("pending", reason, 1, b"original challenge", 403), tuple(saved))

    def test_permanent_error_allows_other_detail_to_save_in_same_live_loop(self):
        watch = Watch(self.store)
        self.head(watch, ["~01", "~02"], next_page=False)
        watch.state["head_due"] = time.time() + 3600
        calls = []
        closed = []
        reason = "HTTP 403"

        class Transport:
            solves = 0

            def get(self, url):
                calls.append(url)
                if len(calls) == 1:
                    raise HTTPFailure(
                        reason,
                        body=b"original detail challenge",
                        status_code=403,
                    )
                body = (
                    '<script type="application/ld+json">'
                    + json.dumps(
                        {
                            "@type": "JobPosting",
                            "url": url,
                            "title": "Job",
                            "description": "Full description",
                        }
                    )
                    + "</script>"
                )
                return body.encode(), 200, url

            def close(self):
                closed.append(True)

        result = run_watch(
            self.store, site(Transport()), state=watch.state, workers=2, max_requests=2
        )
        self.assertFalse(result["fatal"])
        self.assertEqual(1, result["detailed_jobs"])
        self.assertEqual(2, len(set(calls)))
        failed = self.store.db.execute(
            "SELECT t.status,t.error,t.attempts,r.body,r.status_code FROM tasks t "
            "JOIN responses r ON r.task_id=t.id WHERE t.url=? AND t.kind='detail'",
            (calls[0],),
        ).fetchone()
        self.assertEqual(("pending", reason, 1, b"original detail challenge", 403), tuple(failed))
        saved = json.loads(
            self.store.db.execute(
                "SELECT data_json FROM records WHERE url=?", (calls[1],)
            ).fetchone()[0]
        )
        self.assertEqual("detail", saved["capture_kind"])
        restarted = Watch(self.store, deepcopy(watch.state))
        self.assertFalse(restarted.fatal)
        self.assertIsNone(restarted.choose(1))

    def test_retryable_429_is_deferred_without_turning_into_unknown_failure(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HTTPFailure("HTTP 429", status_code=429)
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        self.assertIsNone(watch.choose(1))
        self.assertFalse(Watch(self.store).fatal)

    def test_local_cooldown_keeps_fresh_detail_priority_after_restart_without_resetting_attempts(
        self,
    ):
        from fl_curiosity.upwork import parser

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        self.head(watch, ["~02"], next_page=False)
        role, fresh = watch.choose(2)
        self.assertTrue(fresh["url"].endswith("~02"))
        failed = Acquisition()
        failed.error = HTTPFailure("Upwork route cooling down")
        watch.accept(role, fresh, failed)
        self.assertEqual(
            ("pending", 1),
            tuple(
                self.store.db.execute(
                    "SELECT status,attempts FROM tasks WHERE id=?", (fresh["id"],)
                ).fetchone()
            ),
        )
        self.assertIsNone(
            self.store.db.execute(
                "SELECT 1 FROM responses WHERE task_id=?", (fresh["id"],)
            ).fetchone()
        )
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET ready_at=0 WHERE id=?", (fresh["id"],))
        resumed = Watch(self.store, deepcopy(watch.state), minimum_poll=0, maximum_poll=0)
        role, retry = resumed.choose(2)
        self.assertEqual(fresh["id"], retry["id"])
        self.assertEqual(2, retry["attempts"])
        body = (
            '<script type="application/ld+json">'
            + json.dumps(
                {
                    "@type": "JobPosting",
                    "url": retry["url"],
                    "title": "Fresh detail",
                    "description": "Full description",
                }
            )
            + "</script>"
        ).encode()
        acquired = Acquisition()
        acquired.body, acquired.status = body, 200
        acquired.page = parser.parse(body, retry["url"], "detail")
        resumed.accept(role, retry, acquired)
        saved = self.store.db.execute(
            "SELECT data_json FROM records WHERE record_id='~02'"
        ).fetchone()[0]
        self.assertEqual("detail", json.loads(saved)["capture_kind"])
        self.assertEqual(
            ("pending", 0),
            tuple(
                self.store.db.execute(
                    "SELECT status,attempts FROM tasks WHERE url=? AND kind='detail'",
                    ("https://www.upwork.com/jobs/~01",),
                ).fetchone()
            ),
        )
        self.assertEqual(
            body,
            self.store.db.execute(
                "SELECT body FROM responses WHERE task_id=?", (fresh["id"],)
            ).fetchone()[0],
        )

    def test_unattempted_newer_detail_wins_and_target_failure_keeps_retry_priority(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        self.head(watch, ["~02"], next_page=False)
        role, fresh = watch.choose(2)
        failed = Acquisition()
        failed.error = HTTPFailure("Upwork route cooling down")
        watch.accept(role, fresh, failed)
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET ready_at=0 WHERE id=?", (fresh["id"],))
        self.head(watch, ["~03"], next_page=False)
        role, newer = watch.choose(2)
        self.assertTrue(newer["url"].endswith("~03"))
        failed.error = HTTPFailure("Upwork target network failure")
        watch.accept(role, newer, failed)
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET ready_at=0 WHERE id=?", (newer["id"],))
        role, retry = watch.choose(2)
        self.assertEqual(fresh["id"], retry["id"])
        self.assertEqual(2, retry["attempts"])

    def test_monitor_holding_result_json_does_not_stop_the_watch(self):
        from unittest.mock import patch
        from fl_curiosity.upwork import watch as watch_module

        actual = watch_module.write_json
        refused = []

        def publish(path, value):
            if Path(path).name == "result.json" and not refused:
                refused.append(path)
                error = PermissionError("held by a reader")
                error.winerror = 5
                raise error
            actual(path, value)

        def fake_run(store, factory, *, checkpoint, **options):
            checkpoint({"head_cycles": 1}, {"fatal": False})
            checkpoint({"head_cycles": 2}, {"fatal": False})
            return {"fatal": False}

        with tempfile.TemporaryDirectory(dir=STATE_TESTS) as tmp:
            state = Path(tmp) / "state"
            arguments = ["--db", str(Path(tmp) / "queue.sqlite"), "--state", str(state)]
            arguments += ["--results", str(Path(tmp) / "v2.sqlite")]
            with (
                patch.object(watch_module, "write_json", side_effect=publish),
                patch.object(watch_module, "run_watch", side_effect=fake_run),
            ):
                self.assertEqual(0, watch_module.main(arguments))
            self.assertEqual(1, len(refused))
            self.assertEqual({"fatal": False}, json.loads((state / "result.json").read_text()))
            schedule = json.loads((state / "schedule.json").read_text())
            self.assertEqual(2, schedule["head_cycles"])

    def test_settled_private_details_stay_out_of_the_scheduling_pass(self):
        from fl_curiosity.upwork import parser, watch as watch_module

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        ids = ["~%02d" % number for number in range(1, 6)]
        self.head(watch, ids, next_page=False)
        with self.store.db:
            self.store.db.execute(
                "UPDATE tasks SET status='failed',error=?,attempts=1 WHERE kind='detail' "
                "AND url NOT LIKE '%~05%'",
                (parser.JOB_PRIVATE,),
            )
        original = watch_module.ROOTS_PER_PASS
        watch_module.ROOTS_PER_PASS = 1
        try:
            role, task = watch.choose(2)
        finally:
            watch_module.ROOTS_PER_PASS = original
        self.assertEqual("detail", role)
        self.assertTrue(task["url"].endswith("~05"))
        plan = " ".join(
            row[3]
            for row in self.store.db.execute(
                "EXPLAIN QUERY PLAN SELECT id FROM tasks "
                "WHERE kind='detail' AND status='pending' AND ready_at<=1"
            )
        )
        self.assertIn("task_ready", plan)

    def test_confirmed_cloudflare_route_block_is_deferred_and_survives_resume(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HTTPFailure("Upwork Cloudflare route blocked", status_code=403)
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        self.assertIsNone(watch.choose(1))
        self.assertFalse(Watch(self.store).fatal)

    def test_known_terminal_solver_proxy_failure_defers_only_its_task(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HTTPFailure(
            "Solver failed: SolverError: ERROR_PROXY_CONNECTION_FAILED",
            status_code=403,
        )
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        self.assertFalse(Watch(self.store).fatal)

    def test_unclassified_403_remains_a_failed_task_without_stopping_other_work(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HTTPFailure("HTTP 403", status_code=403)
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        self.assertFalse(Watch(self.store).fatal)
        self.assertIsNone(watch.candidate(task["run_id"], "never-retry", "detail"))

    def test_private_listing_is_unavailable_without_stopping_other_details(self):
        from fl_curiosity.upwork.details import detail_summary

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01", "~02"], next_page=False)
        role, task = watch.choose(1)
        failed = Acquisition()
        failed.error = HTTPFailure("upwork_job_private_listing", status_code=403)
        watch.accept(role, task, failed)
        self.assertFalse(watch.fatal)
        self.assertFalse(Watch(self.store).fatal)
        self.assertEqual(detail_summary(self.store)["unavailable_jobs"], 1)
        self.assertNotEqual(watch.choose(1)[1]["id"], task["id"])

    def test_crashed_claim_resumes_after_restart_and_saved_head_failure_stays_isolated(self):
        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        role, task = watch.choose(0)
        self.store.reset_running([task["run_id"]])
        resumed = Watch(self.store, watch.state, minimum_poll=0, maximum_poll=0)
        self.assertEqual(task["id"], resumed.choose(0)[1]["id"])
        owned = dict(
            self.store.db.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
        )
        self.store.fail(owned, "HTTP 403")
        restarted = Watch(self.store, resumed.state)
        self.assertFalse(restarted.fatal)
        self.assertIsNone(restarted.state["head_run"])
        self.assertIsNone(restarted.candidate(owned["run_id"], "never-retry"))

    def test_commit_before_checkpoint_crash_recovers_head_and_orphan_partition(self):
        from copy import deepcopy
        from fl_curiosity.upwork import parser

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        role, task = watch.choose(0)
        checkpoint = deepcopy(watch.state)
        body = b'<main><article><a href="/jobs/~01">Job</a></article></main>'
        acquired = Acquisition()
        acquired.body = body
        acquired.status = 200
        acquired.page = parser.parse(body, SOURCE, "listing")
        watch.accept(role, task, acquired)
        orphan = watch.create(SOURCE.replace("page=1", "page=2"), "global_backfill")
        recovered = Watch(self.store, checkpoint, minimum_poll=0, maximum_poll=0)
        self.assertIsNone(recovered.state["head_run"])
        self.assertEqual(["~01"], recovered.state["last_head_ids"])
        self.assertEqual(
            orphan, recovered.state["partitions"][SOURCE.replace("page=1", "page=2")]["run"]
        )
        self.assertNotEqual(task["run_id"], recovered.choose(0)[1]["run_id"])
        self.assertEqual("detail", recovered.choose(1)[0])

    def test_completed_head_restart_restores_one_catchup_run_from_persisted_state(self):
        from fl_curiosity.upwork import parser

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"])
        _, task = watch.choose(0)
        checkpoint = deepcopy(watch.state)
        state_path = Path(self.tmp.name) / "schedule.json"
        state_path.write_text(json.dumps(checkpoint), encoding="utf-8")
        body = (
            '<main><article><a href="/jobs/~02">Job</a></article></main>'
            '<a data-test="next-page" href="'
            + html.escape(SOURCE.replace("page=1", "page=2"))
            + '"></a>'
        ).encode()
        acquired = Acquisition()
        acquired.body, acquired.status = body, 200
        acquired.page = parser.parse(body, SOURCE, "listing")
        self.assertTrue(
            save_task(self.store, parser, task, acquired, followup_policy=lambda page, current: [])
        )
        original_response = tuple(
            self.store.db.execute(
                "SELECT * FROM responses WHERE task_id=?", (task["id"],)
            ).fetchone()
        )
        database = self.store.path
        self.store.close()
        # Exit after SQL recovery without updating the old JSON checkpoint.
        # The next process must recover that same catchup, even after completion.
        script = """
import json, runpy, sys
runpy.run_path(sys.argv[1], run_name="_offline_bootstrap")
from fl_curiosity.store import Store
from fl_curiosity.tests.fake import site
from fl_curiosity.upwork.watch import Watch
store = Store(sys.argv[2])
try:
    with open(sys.argv[3], encoding="utf-8") as handle:
        state = json.load(handle)
    watch = Watch(store, state, minimum_poll=0, maximum_poll=0)
    print(json.dumps(watch.state["sweep"]))
finally:
    store.close()
"""
        result = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                "-B",
                "-c",
                script,
                str(REPO_ROOT / "run.py"),
                str(database),
                str(state_path),
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        recovered_sweep = json.loads(result.stdout)
        self.assertIsNotNone(recovered_sweep)
        self.store = Store(database)
        self.addCleanup(self.store.close)
        resumed = Watch(self.store, json.loads(state_path.read_text(encoding="utf-8")))
        self.assertEqual(recovered_sweep, resumed.state["sweep"])
        self.assertEqual(["~01"], resumed.state["sweep"]["boundary"])
        self.assertEqual(["~02"], resumed.state["last_head_ids"])
        scope = "global_catchup:" + task["run_id"]
        self.assertEqual(
            1,
            self.store.db.execute("SELECT count(*) FROM runs WHERE scope=?", (scope,)).fetchone()[
                0
            ],
        )
        role, catchup = resumed.choose(1)
        self.assertEqual("catchup", role)
        self.assertEqual(SOURCE.replace("page=1", "page=2"), catchup["url"])
        overlap = Acquisition()
        overlap.body, overlap.status = b"overlap", 200
        overlap.page = Page([Record("~01", "job", "Job", parser.BASE + "/jobs/~01")], [])
        resumed.accept(role, catchup, overlap)
        self.assertIsNone(resumed.state["sweep"])
        self.assertEqual("complete", self.store.summary(catchup["run_id"])["status"])
        repeated = Watch(self.store, json.loads(state_path.read_text(encoding="utf-8")))
        self.assertIsNone(repeated.state["sweep"])
        self.assertEqual(
            "complete",
            self.store.db.execute(
                "SELECT status FROM runs WHERE id=?", (catchup["run_id"],)
            ).fetchone()[0],
        )
        self.assertEqual(
            1,
            self.store.db.execute("SELECT count(*) FROM runs WHERE scope=?", (scope,)).fetchone()[
                0
            ],
        )
        self.assertEqual(
            1,
            self.store.db.execute(
                "SELECT count(*) FROM tasks WHERE run_id=?", (catchup["run_id"],)
            ).fetchone()[0],
        )
        self.assertEqual(
            original_response,
            tuple(
                self.store.db.execute(
                    "SELECT * FROM responses WHERE task_id=?", (task["id"],)
                ).fetchone()
            ),
        )
        self.assertEqual(checkpoint, json.loads(state_path.read_text(encoding="utf-8")))
        with self.store.db:
            self.store.db.execute(
                "UPDATE tasks SET status='failed',error=? WHERE id=?",
                ("HTTP 404", catchup["id"]),
            )
        original_task = dict(
            self.store.db.execute("SELECT * FROM tasks WHERE id=?", (catchup["id"],)).fetchone()
        )
        blocked = Watch(self.store, json.loads(state_path.read_text(encoding="utf-8")))
        self.assertFalse(blocked.fatal)
        self.assertIsNone(blocked.state["sweep"])
        self.assertEqual(
            original_task,
            dict(
                self.store.db.execute("SELECT * FROM tasks WHERE id=?", (catchup["id"],)).fetchone()
            ),
        )

    def test_long_active_detail_keeps_claim_while_stop_drains_and_checkpoints(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        watch = Watch(self.store, minimum_poll=0, maximum_poll=0)
        self.head(watch, ["~01"], next_page=False)
        started, release, finished = (threading.Event() for _ in range(3))
        wall = [time.time()]
        initial_time = wall[0]
        controller = threading.get_ident()
        closed = []

        class Stop(threading.Event):
            def is_set(self):
                if threading.get_ident() == controller and started.is_set():
                    wall[0] += 100
                    self.set()
                    if wall[0] - initial_time >= 1100:
                        release.set()
                return super().is_set()

        stop = Stop()

        class Transport:
            def get(self, url):
                if "/jobs/~" in url:
                    started.set()
                    if not release.wait(5):
                        raise RuntimeError("Detail result was not released")
                    finished.set()
                    body = (
                        '<script type="application/ld+json">'
                        + json.dumps(
                            {"@type": "JobPosting", "title": "Job", "description": "Description"}
                        )
                        + "</script>"
                    )
                    return body.encode(), 200, url
                if not started.wait(5):
                    raise RuntimeError("Detail worker did not start")
                return b'<main><article><a href="/jobs/~02">Job</a></article></main>', 200, url

            def close(self):
                closed.append(True)

        def checkpoint(state, result):
            if started.is_set() and not finished.is_set():
                wall[0] += 200

        clock = SimpleNamespace(time=lambda: wall[0], monotonic=time.monotonic)
        try:
            with (
                patch("fl_curiosity.store.time", SimpleNamespace(time=lambda: wall[0])),
                patch("fl_curiosity.upwork.watch.time", clock),
            ):
                result = run_watch(
                    self.store,
                    site(Transport()),
                    state=watch.state,
                    workers=2,
                    minimum_poll=0,
                    maximum_poll=0,
                    max_requests=2,
                    stop=stop,
                    checkpoint=checkpoint,
                )
        finally:
            release.set()
        self.assertGreaterEqual(wall[0] - initial_time, 1100)
        self.assertFalse(result["fatal"])
        detail = self.store.db.execute(
            "SELECT t.* FROM tasks t JOIN runs r ON r.id=t.run_id "
            "WHERE r.scope='detail' AND t.url=?",
            ("https://www.upwork.com/jobs/~01",),
        ).fetchone()
        self.assertEqual("done", detail["status"])
        self.assertEqual(1, detail["attempts"])
        self.assertIsNone(detail["owner"])

    def test_global_live_loop_saves_without_waiting_for_a_whole_batch(self):
        entered = threading.Event()
        released = threading.Event()
        lock = threading.Lock()
        heads = [0]

        class Transport:
            solves = 0

            def get(self, url):
                if "/jobs/~" in url:
                    entered.set()
                    if not released.wait(3):
                        raise RuntimeError("Head lane stalled")
                    body = (
                        '<script type="application/ld+json">'
                        + json.dumps(
                            {"@type": "JobPosting", "title": "Job", "description": "Description"}
                        )
                        + "</script>"
                    )
                else:
                    with lock:
                        heads[0] += 1
                        number = heads[0]
                    if number == 2:
                        if not entered.wait(3):
                            raise RuntimeError("Detail lane stalled")
                        released.set()
                    body = '<main><article><a href="/jobs/~01">Job</a></article></main>'
                return body.encode(), 200, url

            def close(self):
                pass

        result = run_watch(
            self.store, site(Transport()), workers=3, minimum_poll=0, maximum_poll=0, max_requests=3
        )
        self.assertFalse(result["fatal"])
        self.assertEqual(1, result["detailed_jobs"])
        self.assertGreaterEqual(heads[0], 2)
