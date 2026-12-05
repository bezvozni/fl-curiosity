"""Positions retain duplicates; only a finished stable chain proves a count mismatch."""

import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fl_curiosity.store import Store
from fl_curiosity.runner import acquire_task, save_task
from fl_curiosity.fiverr.internals.campaign import build_plan
from fl_curiosity.fiverr.internals.catalogue import Catalogue
from fl_curiosity.fiverr.internals.rankings import CampaignParser, RankingStore
from fl_curiosity.tests.paths import TMP_DIR

PATH = "/categories/video-animation/video-art/ai-video-art"


def listing(row, number, ids, total, more=False):
    return json.dumps(
        {
            "listingAttributes": {
                "page": number,
                "sortBy": row["sort"],
                "activeFilters": {row["filter_name"]: [row["filter_value"]]},
            },
            "rawListingData": {"has_more": more, "num_found": total},
            "listings": [
                {
                    "gigs": [
                        {
                            "gig_id": gid,
                            "title": "Video " + str(gid),
                            "gig_url": "https://www.fiverr.com/editor/video-" + str(gid),
                            "seller_name": "editor",
                            "pos": i,
                            "type": "promoted_gigs" if i == 0 else "native",
                        }
                        for i, gid in enumerate(ids)
                    ]
                }
            ],
        }
    ).encode()


class RankingTests(unittest.TestCase):
    def setUp(self):
        directory = TMP_DIR / "ranking-tests"
        directory.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=directory)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = Store(self.root / "queue.sqlite")
        self.addCleanup(self.store.close)
        self.plan = build_plan([PATH])
        self.row = self.plan["slices"][0]
        self.run = self.store.start("fiverr", self.row["url"])
        self.adapter = CampaignParser(self.plan)
        self.rankings = RankingStore(self.store.db, self.plan)

    def save(self, number, ids, total, more=False, *, run=None, row=None):
        run, row = run or self.run, row or self.row
        url = row["url"].replace("page=1", "page=" + str(number))
        with self.store.db:
            self.store.db.execute(
                "INSERT OR IGNORE INTO tasks(run_id,url,kind) VALUES(?,?,'listing')", (run, url)
            )
        tid = self.store.db.execute(
            "SELECT id FROM tasks WHERE run_id=? AND url=?", (run, url)
        ).fetchone()[0]
        task = self.store.claim(run, "test", task_id=tid)
        body = listing(row, number, ids, total, more)
        self.store.finish(task, self.adapter.parse(body, url), body, follow=False)
        return tid

    def report(self, row=None):
        self.rankings.sync()
        reports = self.rankings.report()["slices"]
        return next(s for s in reports if s["url"] == (row or self.row)["url"])

    def exported(self):
        path = self.root / "positions.csv"
        self.rankings.export_positions(path)
        with path.open(encoding="utf-8-sig", newline="") as stream:
            return list(csv.DictReader(stream))

    def test_continuous_rank_uses_observed_counts_retains_duplicates_and_native_flags(self):
        self.save(1, [1, 1, 2], 4, more=True)
        self.save(2, [2, 3, 4], 4)
        result = self.report()["passes"][0]
        self.assertEqual(
            (result["coverage"], result["unique_gigs"], result["appearances"]), ("equal", 4, 6)
        )
        self.assertEqual(result["duplicate_appearances"], 2)
        rows = self.exported()
        self.assertEqual([r["observed_position"] for r in rows], [str(i) for i in range(1, 7)])
        self.assertEqual([r["gig_id"] for r in rows], ["1", "1", "2", "2", "3", "4"])
        self.assertEqual(rows[3]["native_type"], "promoted_gigs")
        self.assertEqual(rows[3]["native_pos"], "0")
        self.assertEqual(rows[3]["position_on_page"], "1")
        self.assertEqual(len(self.rankings.report()["slices"]), 10)
        self.assertFalse(self.rankings.report()["all_chains_finished"])
        self.assertEqual(self.rankings.sync(), 0)

    def test_missing_page_never_invents_global_rank_or_count_mismatch(self):
        self.save(1, [1, 2], 1, more=True)
        self.save(3, [3], 1)
        result = self.report()["passes"][0]
        self.assertEqual((result["chain_status"], result["coverage"]), ("page_gap", "incomplete"))
        self.assertEqual([r["observed_position"] for r in self.exported()], ["1", "2", ""])

    def test_terminal_and_stable_counts_distinguish_less_greater_zero_and_unknown(self):
        for ids, total, coverage in (
            ([1], 2, "less"),
            ([1, 2], 1, "greater"),
            ([], 0, "equal"),
            ([1], None, "total_unknown"),
        ):
            run = self.store.start("fiverr", self.row["url"], fresh=True)
            self.save(1, ids, total, run=run)
            result = self.report()["passes"][-1]
            self.assertTrue(result["complete"])
            self.assertEqual(result["coverage"], coverage)

    def test_drift_and_unknown_pages_are_not_confirmed_mismatches(self):
        self.save(1, [1], 4, more=True)
        self.save(2, [2], 3)
        result = self.report()["passes"][0]
        self.assertEqual(result["coverage"], "total_drift")
        self.assertEqual(result["reported_totals"], [4, 3])
        run = self.store.start("fiverr", self.row["url"], fresh=True)
        self.save(1, [1], None, more=True, run=run)
        self.save(2, [2], 3, run=run)
        self.assertEqual(self.report()["passes"][-1]["coverage"], "total_unknown")

    def test_failed_blocked_pending_and_unfinished_are_explicit(self):
        self.save(1, [1], 9, more=True)
        self.assertEqual(self.report()["passes"][0]["chain_status"], "incomplete")
        with self.store.db:
            self.store.db.execute(
                "INSERT INTO tasks(run_id,url,kind,status) VALUES(?,?,'listing','blocked')",
                (self.run, self.row["url"].replace("page=1", "page=2")),
            )
        self.assertEqual(self.report()["passes"][0]["chain_status"], "blocked")
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET status='failed' WHERE status='blocked'")
        self.assertEqual(self.report()["passes"][0]["chain_status"], "failed")
        self.assertEqual(self.report()["passes"][0]["coverage"], "incomplete")

    def test_same_gig_in_two_filters_and_two_passes_keeps_every_capture(self):
        self.save(1, [1], 1)
        second = self.plan["slices"][2]
        other = self.store.start("fiverr", second["url"])
        self.save(1, [1], 1, row=second, run=other)
        newer = self.store.start("fiverr", self.row["url"], fresh=True)
        self.save(1, [1], 1, run=newer)
        self.assertEqual(len(self.report()["passes"]), 2)
        self.assertEqual(len(self.report(second)["passes"]), 1)
        self.assertEqual(len(self.exported()), 3)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM records").fetchone()[0], 1)

    def test_response_hash_and_immutable_capture_conflicts_stop_projection(self):
        tid = self.save(1, [1], 1)
        with self.store.db:
            self.store.db.execute("UPDATE responses SET sha256='bad' WHERE task_id=?", (tid,))
        with self.assertRaisesRegex(ValueError, "hash_mismatch"):
            self.rankings.sync()
        import hashlib

        with self.store.db:
            self.store.db.execute(
                "UPDATE responses SET sha256=? WHERE task_id=?",
                (hashlib.sha256(listing(self.row, 1, [1], 1)).hexdigest(), tid),
            )
        self.rankings.sync()
        with self.store.db:
            self.store.db.execute(
                "UPDATE responses SET fetched_at=fetched_at+1 WHERE task_id=?", (tid,)
            )
        with self.assertRaisesRegex(ValueError, "capture_changed"):
            self.rankings.sync()
        self.assertEqual(
            self.store.db.execute("SELECT count(*) FROM fiverr_ranking_hits").fetchone()[0], 1
        )

    def test_ignored_filter_or_sort_is_rejected_before_saving_followups(self):
        body = listing(self.row, 1, [1], 1)
        for change in ({"activeFilters": {}}, {"sortBy": "new"}):
            data = json.loads(body)
            data["listingAttributes"].update(change)
            with self.assertRaisesRegex(ValueError, "response_context_mismatch"):
                self.adapter.parse(json.dumps(data).encode(), self.row["url"])
        for suffix in ("&offset=-21", "&ref=seller_location:UA"):
            with self.assertRaises(ValueError):
                self.adapter.parse(body, self.row["url"] + suffix)

    def test_rejected_server_context_retains_raw_failure_without_detail_tasks(self):
        body = listing(self.row, 1, [1], 1)
        wrong = json.loads(body)
        wrong["listingAttributes"]["activeFilters"] = {}
        body = json.dumps(wrong).encode()
        task = self.store.claim(self.run, "test")

        class Transport:
            def get(self, url):
                return body, 200, url

        result = acquire_task(self.adapter, Transport(), task)
        self.assertFalse(save_task(self.store, self.adapter, task, result))
        state = self.store.db.execute(
            "SELECT status,error FROM tasks WHERE id=?", (task["id"],)
        ).fetchone()
        self.assertEqual(tuple(state), ("failed", "fiverr_campaign_response_context_mismatch"))
        self.assertEqual(self.store.db.execute("SELECT body FROM responses").fetchone()[0], body)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM tasks").fetchone()[0], 1)

    def test_existing_unresolved_task_does_not_prevent_campaign_bootstrap(self):
        catalogue = Catalogue(self.root / "guarded", campaign_plan=self.plan)
        try:
            with (
                patch.object(catalogue, "global_error", return_value=True),
                patch.object(catalogue, "verify_files", return_value=True),
                patch.object(catalogue, "bootstrap", return_value=False) as bootstrap,
            ):
                result = catalogue.run(workers=1, media_workers=1, pause=0)
            bootstrap.assert_called_once()
            self.assertNotEqual(result["stop_reason"], "uncertain_acquisition_or_solver")
        finally:
            catalogue.close()

    def test_service_passes_one_manifest_path_instead_of_expanding_all_urls(self):
        from fl_curiosity.fiverr.internals import service
        from fl_curiosity.artifacts import write_json

        manifest = self.root / "campaign.json"
        write_json(manifest, self.plan)
        with patch.object(service, "supervise", return_value=0) as supervise:
            self.assertEqual(
                service.main(["--directory", str(self.root), "--campaign", str(manifest)]), 0
            )
        command = supervise.call_args.args[1]
        self.assertEqual(command[command.index("--campaign") + 1], str(manifest.resolve()))
        self.assertNotIn("--category", command)
        self.assertFalse(any(row["url"] in command for row in self.plan["slices"]))

    def test_known_gig_url_alias_reuses_detail_but_keeps_both_listing_observations(self):
        from fl_curiosity.fiverr.internals.scope import CategoryScope

        catalogue = Catalogue(self.root / "aliases", campaign_plan=self.plan)
        try:
            catalogue.bootstrap()
            catalogue.scope = CategoryScope(
                catalogue.queue, catalogue.category_urls, catalogue.config["id"]
            )
            catalogue.queue.scope = catalogue.scope
            detail_ids = set()
            for i, row in enumerate(self.plan["slices"][:2]):
                run_id = catalogue.run_id(row["url"])
                body = listing(row, 1, [1], 1)
                if i:
                    data = json.loads(body)
                    data["listings"][0]["gigs"][0][
                        "gig_url"
                    ] = "https://www.fiverr.com/editor/renamed-video"
                    body = json.dumps(data).encode()
                page = catalogue.adapter.parse(body, row["url"])
                task = catalogue.queue.claim(run_id, "test", kinds=("listing",))
                page.followups = catalogue.followups(page, task)
                catalogue.queue.finish(task, page, body)
                catalogue.scope.sync()
                detail_ids.update(
                    r[0]
                    for r in catalogue.queue.db.execute("SELECT id FROM tasks WHERE kind='detail'")
                )
            self.assertEqual(len(detail_ids), 1)
            self.assertEqual(
                catalogue.queue.db.execute(
                    "SELECT count(*) FROM observations WHERE record_id='1'"
                ).fetchone()[0],
                2,
            )
            members = [
                r[0]
                for r in catalogue.queue.db.execute(
                    "SELECT child_task_id FROM fiverr_category_scope_links WHERE child_task_id=?",
                    (next(iter(detail_ids)),),
                )
            ]
            self.assertEqual(len(members), 2)
        finally:
            catalogue.close()

    def test_catalogue_uses_existing_collection_and_campaign_without_directory_network(self):
        directory = self.root / "catalogue"
        calls = []
        row_by_url = {row["url"]: row for row in self.plan["slices"]}

        class Transport:
            solves = 0

            def get(self, url):
                calls.append(url)
                return listing(row_by_url[url], 1, [], 0), 200, url

            def close(self):
                pass

        catalogue = Catalogue(directory, campaign_plan=self.plan, transport_factory=Transport)
        try:
            collection_id = catalogue.config["id"]
            with patch.object(catalogue, "verify_files", return_value=True):
                result = catalogue.run(
                    workers=1, media_workers=1, batch_requests=10, pause=0, min_free_bytes=0
                )
            self.assertEqual(result["status"], "frontier_exhausted")
            self.assertEqual(set(calls), set(row_by_url))
            self.assertEqual(len(calls), 10)
            report = json.loads((directory / "campaign-report.json").read_text(encoding="utf-8"))
            self.assertTrue(report["all_chains_finished"])
            self.assertTrue(report["all_counts_match"])
            self.assertTrue(all(s["passes"][0]["coverage"] == "equal" for s in report["slices"]))
        finally:
            catalogue.close()
        resumed = Catalogue(directory, campaign_plan=self.plan, transport_factory=Transport)
        try:
            self.assertEqual(resumed.config["id"], collection_id)
            self.assertTrue(resumed.bootstrap())
            self.assertEqual(
                resumed.queue.db.execute("SELECT count(*) FROM runs").fetchone()[0], 10
            )
        finally:
            resumed.close()

    def test_access_response_is_recorded_and_the_campaign_goes_on(self):
        from fl_curiosity.transport import HTTPFailure

        for status in (200, 403, 429):
            directory = self.root / str(status)
            calls = []

            class Transport:
                solves = 0

                def get(self, url):
                    calls.append(url)
                    raise HTTPFailure(
                        "HTTP 429" if status == 429 else "Browser challenge",
                        body=b"fixture",
                        status_code=status,
                        blocked=status != 429,
                    )

                def close(self):
                    pass

            catalogue = Catalogue(directory, campaign_plan=self.plan, transport_factory=Transport)
            try:
                with patch.object(catalogue, "wait_for_retry", return_value=False):
                    catalogue.run(workers=1, batch_requests=4, pause=0)
                self.assertFalse((directory / "stop.requested").exists())
                # Every slice is still requested after the first protection answer.
                self.assertEqual(len(set(calls)), len(self.plan["slices"]))
                saved = [
                    json.loads(path.read_text())
                    for path in (directory / "incidents").glob("*.json")
                ]
                self.assertTrue(saved)
                self.assertEqual({item["response"]["status_code"] for item in saved}, {status})
            finally:
                catalogue.close()


if __name__ == "__main__":
    unittest.main()
