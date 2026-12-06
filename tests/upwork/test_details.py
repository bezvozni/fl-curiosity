"""Found cards feed one durable detail acquisition per Upwork ID."""

import html
import json
from pathlib import Path
import tempfile
import unittest

from fl_curiosity.model import Page, Record
from fl_curiosity.store import Store
from fl_curiosity.transport import HTTPFailure
from fl_curiosity.upwork import parser
from fl_curiosity.upwork.details import collect_details
from fl_curiosity.upwork.dom_parser import Catalogue
from fl_curiosity.tests.paths import STATE_TESTS, UPWORK_FIXTURES


class DetailTests(unittest.TestCase):
    def setUp(self):
        root = STATE_TESTS
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / "orders.sqlite")
        self.addCleanup(self.store.close)
        self.catalogue = Catalogue(self.root / "catalogue.sqlite")
        self.addCleanup(self.catalogue.db.close)
        self.source = parser.start_url("video")
        self.responses = {}
        self.calls = []
        self.closed = []
        run = UPWORK_FIXTURES / "runs/slow-2026-09-25T14-56-44-126Z"
        items = json.loads((run / "queue.json").read_bytes())["items"][:2]
        self.records = []
        for item in items:
            capture = json.loads((run / item["raw_file"]).read_bytes())
            identity, url = parser.job_link(capture["url"])
            self.records.append(Record(identity, "job", capture["title"], url, "Card brief"))
            self.responses[url] = (
                "<main><h1>"
                + html.escape(capture["title"])
                + "</h1>"
                + "".join(
                    "<div>" + html.escape(line) + "</div>"
                    for line in capture["main_text"].splitlines()
                )
                + "</main>"
            ).encode()
        self.add_cards(self.records)

    def add_cards(self, records):
        run = self.store.start("upwork", self.source, fresh=True, scope="discovery")
        task = self.store.claim(run, "cards")
        self.store.finish(task, Page(records, []), b"saved source card fixture")

    def factory(self):
        case = self

        class Transport:
            solves = 0

            def get(self, url):
                case.calls.append(url)
                value = case.responses[url]
                if isinstance(value, Exception):
                    raise value
                return value, 200, url

            def close(self):
                case.closed.append(True)

        return Transport()

    def retry_pause_passes(self):
        """Every failed page waits for its retry pause; let that time pass."""
        with self.store.db:
            self.store.db.execute("UPDATE tasks SET ready_at=0 WHERE status='pending'")

    def collect(self, **kwargs):
        return collect_details(
            self.store,
            transport_factory=self.factory,
            catalogue=self.catalogue,
            max_requests=10,
            pause=0,
            **kwargs,
        )

    def test_rich_details_are_saved_once_and_cards_cannot_overwrite_them(self):
        result = self.collect(workers=2)
        self.assertEqual(2, result["detailed_jobs"])
        self.assertEqual(2, result["rich_detail_jobs"])
        self.assertEqual(0, result["pending_jobs"])
        self.assertEqual(2, len(self.calls))
        payloads = [
            json.loads(row[0]) for row in self.store.db.execute("SELECT data_json FROM records")
        ]
        self.assertTrue(all(row["capture_kind"] == "detail" for row in payloads))
        self.assertTrue(all("client" in row["data"]["normalized"] for row in payloads))
        self.assertTrue(all("activity" in row["data"]["normalized"] for row in payloads))
        self.assertTrue(all(len(row["description"]) > len("Card brief") for row in payloads))
        self.add_cards(self.records)
        again = self.collect(workers=2)
        self.assertEqual(0, again["requests_this_invocation"])
        self.assertEqual(2, len(self.calls))
        self.assertTrue(
            all(
                json.loads(row[0])["capture_kind"] == "detail"
                for row in self.store.db.execute("SELECT data_json FROM records")
            )
        )
        self.assertEqual(
            2, self.catalogue.db.execute("SELECT count(*) FROM observations").fetchone()[0]
        )

    def test_jsonld_contract_suffix_keeps_verified_visible_detail_fields(self):
        record = self.records[0]
        native_title = record.title + " - Contract to Hire"
        before = parser.parse(self.responses[record.url], record.url, "detail").records[0]
        source = {
            "@type": "JobPosting",
            "title": native_title,
            "url": record.url,
            "description": before.description,
        }
        self.responses[record.url] += (
            '<script type="application/ld+json">' + json.dumps(source) + "</script>"
        ).encode()
        self.collect(workers=1)
        value = json.loads(
            self.store.db.execute(
                "SELECT data_json FROM records WHERE record_id=?", (record.id,)
            ).fetchone()[0]
        )
        self.assertEqual(native_title, value["title"])
        self.assertEqual(native_title, value["data"]["source"]["title"])
        self.assertEqual(record.title, value["data"]["normalized"]["title"])
        self.assertIn("client", value["data"]["normalized"])

    def test_only_safe_terminal_challenge_retries_next_cycle(self):
        for record in self.records:
            self.responses[record.url] = HTTPFailure(
                "Not enough lease lifetime for solver", blocked=True, permanent=True
            )
        blocked = self.collect(workers=1)
        self.assertFalse(blocked["fatal"])
        self.assertGreater(blocked["retrying_jobs"], 0)
        first_calls = len(self.calls)
        self.collect(workers=1)
        self.assertEqual(len(self.calls), first_calls)
        self.retry_pause_passes()
        self.collect(workers=1)
        self.assertGreater(len(self.calls), first_calls)

    def test_unknown_paid_outcome_is_retried_in_the_next_cycle_without_stopping_other_id(self):
        for record in self.records:
            self.responses[record.url] = HTTPFailure(
                "Solver failed: SolverUnsettled", blocked=True, permanent=True
            )
        result = self.collect(workers=1)
        self.assertFalse(result["fatal"])
        self.assertEqual(2, result["requests_this_invocation"])
        self.assertEqual("request_budget", result["stop_reason"])
        self.assertEqual(2, len(self.calls))
        first_calls = len(self.calls)
        self.retry_pause_passes()
        again = self.collect(workers=1)
        self.assertFalse(again["fatal"])
        # A CAPTCHA that may have been paid is retried anyway (ADR-0007).
        self.assertGreater(len(self.calls), first_calls)

    def test_typed_unresolved_attempt_is_retried_in_a_later_detail_cycle(self):
        first, second = self.records
        self.responses[first.url] = HTTPFailure(
            "Solver failed: SolverAttemptUnresolved", blocked=True, permanent=True
        )
        result = self.collect(workers=1)
        self.assertFalse(result["fatal"])
        self.retry_pause_passes()
        result = self.collect(workers=1)
        self.assertFalse(result["fatal"])
        self.assertEqual(1, result["detailed_jobs"])
        self.assertEqual(2, self.calls.count(first.url))
        self.assertEqual(1, self.calls.count(second.url))

    def test_failed_detail_commit_stops_batch_and_restart_before_new_requests(self):
        from unittest.mock import patch
        import sqlite3

        with patch.object(
            self.store, "finish", side_effect=sqlite3.IntegrityError("controlled commit failure")
        ):
            result = self.collect(workers=1)
        self.assertTrue(result["fatal"])
        self.assertEqual("task_error", result["stop_reason"])
        self.assertEqual(1, result["requests_this_invocation"])
        self.assertEqual(1, len(self.calls))
        saved = self.store.db.execute(
            "SELECT status,error,attempts FROM tasks WHERE url=? AND kind='detail'",
            (self.calls[0],),
        ).fetchone()
        self.assertEqual(("pending", "IntegrityError", 1), tuple(saved))
        before = list(self.calls)
        restarted = self.collect(workers=1)
        self.assertTrue(restarted["fatal"])
        self.assertEqual(before, self.calls)

    def test_unknown_hub_acquisition_leaves_no_response_and_is_retried_later(self):
        first, second = self.records
        reason = "Hub lease acquisition outcome unknown"
        self.responses[first.url] = HTTPFailure(reason, blocked=True, permanent=True)
        result = self.collect(workers=1)
        self.assertFalse(result["fatal"])
        self.assertEqual(1, result["detailed_jobs"])
        self.assertEqual(1, self.calls.count(first.url))
        self.assertEqual(1, self.calls.count(second.url))
        failed = dict(
            self.store.db.execute(
                "SELECT * FROM tasks WHERE url=? AND kind='detail'", (first.url,)
            ).fetchone()
        )
        self.assertEqual(
            ("pending", reason, 1), (failed["status"], failed["error"], failed["attempts"])
        )
        self.assertIsNone(
            self.store.db.execute(
                "SELECT 1 FROM responses WHERE task_id=?", (failed["id"],)
            ).fetchone()
        )
        self.retry_pause_passes()
        restarted = self.collect(workers=1)
        self.assertFalse(restarted["fatal"])
        self.assertEqual(2, self.calls.count(first.url))

    def test_generic_solver_error_saves_other_detail_and_is_retried_later(self):
        first, second = self.records
        reason = "Solver failed: SolverError"
        self.responses[first.url] = HTTPFailure(
            reason,
            body=b"original detail challenge",
            status_code=403,
            blocked=True,
            permanent=True,
        )
        result = self.collect(workers=1)
        self.assertFalse(result["fatal"])
        self.assertEqual(1, result["detailed_jobs"])
        self.assertEqual(1, self.calls.count(first.url))
        self.assertEqual(1, self.calls.count(second.url))
        saved = self.store.db.execute(
            "SELECT t.status,t.error,t.attempts,r.body,r.status_code FROM tasks t "
            "JOIN responses r ON r.task_id=t.id WHERE t.url=? AND t.kind='detail'",
            (first.url,),
        ).fetchone()
        self.assertEqual(("pending", reason, 1, b"original detail challenge", 403), tuple(saved))
        self.retry_pause_passes()
        restarted = self.collect(workers=1)
        self.assertFalse(restarted["fatal"])
        self.assertEqual(2, self.calls.count(first.url))

    def test_http404_is_kept_explicit_and_does_not_resubmit_or_hide_other_projects(self):
        self.responses[self.records[0].url] = HTTPFailure(
            "HTTP 404", status_code=404, permanent=True
        )
        first = self.collect(workers=1)
        self.assertFalse(first["fatal"])
        result = self.collect(workers=1)
        self.assertEqual(1, result["not_found_jobs"])
        self.assertEqual(1, result["detailed_jobs"])
        self.assertEqual(1, self.calls.count(self.records[0].url))

    def test_request_budget_and_stop_leave_pending_details_for_resume(self):
        stopped = self.collect(workers=2, stop_requested=lambda: True)
        self.assertEqual(0, stopped["requests_this_invocation"])
        self.assertEqual(2, stopped["pending_jobs"])
        one = collect_details(
            self.store, transport_factory=self.factory, max_requests=1, pause=0, workers=2
        )
        self.assertEqual(1, one["detailed_jobs"])
        self.assertEqual(1, one["pending_jobs"])
        resumed = self.collect(workers=2)
        self.assertEqual(2, resumed["detailed_jobs"])

    def test_known_challenge_does_not_starve_another_unattempted_id(self):
        first = self.records[0]
        self.responses[first.url] = HTTPFailure("Browser challenge", blocked=True, permanent=True)
        for _ in range(3):
            collect_details(
                self.store, transport_factory=self.factory, max_requests=1, workers=1, pause=0
            )
        self.assertEqual(1, self.calls.count(self.records[1].url))
        self.assertEqual(
            1,
            self.store.db.execute(
                "SELECT count(*) FROM records WHERE json_extract(data_json,'$.capture_kind')='detail'"
            ).fetchone()[0],
        )

    def test_new_discovery_is_added_after_previous_details_are_complete(self):
        self.collect(workers=2)
        url = "https://www.upwork.com/jobs/~099999"
        new = Record("~099999", "job", "New discovery", url, "Short card")
        self.add_cards([new])
        native = {
            "@type": "JobPosting",
            "title": new.title,
            "description": "New full description",
            "url": url,
        }
        self.responses[url] = (
            '<script type="application/ld+json">' + json.dumps(native) + "</script>"
        ).encode()
        result = self.collect(workers=2)
        self.assertEqual(1, result["requests_this_invocation"])
        self.assertEqual(3, result["detailed_jobs"])
        self.assertEqual(2, result["rich_detail_jobs"])
        self.assertEqual(3, len(self.calls))

    def test_explicit_unavailable_http200_is_not_a_detail_and_does_not_stop_other_ids(self):
        record = self.records[0]
        self.responses[record.url] = (
            '<link rel="canonical" href="'
            + record.url
            + '"><main><p>This job is no longer available.</p><h4>Want to browse more jobs?</h4><a>Browse jobs</a></main>'
        ).encode()
        self.collect(workers=1)
        result = self.collect(workers=1)
        self.assertFalse(result["fatal"])
        self.assertEqual(1, result["unavailable_jobs"])
        self.assertEqual(0, result["not_found_jobs"])
        self.assertEqual(1, result["detailed_jobs"])
        self.assertEqual(1, self.calls.count(record.url))
        row = self.store.db.execute(
            "SELECT r.status_code,t.status,t.error FROM responses r JOIN tasks t ON t.id=r.task_id WHERE t.url=? AND t.kind='detail'",
            (record.url,),
        ).fetchone()
        self.assertEqual((200, "failed", parser.JOB_UNAVAILABLE), tuple(row))

    def test_unavailable_words_inside_valid_job_do_not_mark_it_removed(self):
        record = self.records[0]
        native = {
            "@type": "JobPosting",
            "url": record.url,
            "title": "A valid job",
            "description": "Explain the message This job is no longer available.",
        }
        body = (
            '<script type="application/ld+json">'
            + json.dumps(native)
            + "</script><main><h1>A valid job</h1></main>"
        ).encode()
        self.assertEqual(record.id, parser.parse(body, record.url, "detail").records[0].id)

    def test_unknown_page_without_main_stays_a_missing_detail_contract(self):
        from fl_curiosity.model import ParseError

        with self.assertRaisesRegex(ParseError, "upwork_project_detail_missing"):
            parser.parse(b"<html><body>Unknown page</body></html>", self.records[0].url, "detail")


if __name__ == "__main__":
    unittest.main()
