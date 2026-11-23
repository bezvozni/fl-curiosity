"""Found cards feed one durable detail acquisition per Upwork ID."""

import html
import json
from pathlib import Path
import tempfile
import unittest

from ..model import Page, Record
from ..store import Store
from ..transport import HTTPFailure
from . import parser
from .details import collect_details
from .dom_parser import Catalogue


class DetailTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).parents[1] / "state/tests"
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
        run = Path(__file__).parent / "runs/slow-2026-09-25T14-56-44-126Z"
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
        self.assertGreater(blocked["blocked_jobs"], 0)
        first_calls = len(self.calls)
        self.collect(workers=1)
        self.assertGreater(len(self.calls), first_calls)

    def test_unknown_paid_outcome_stops_without_retry_or_skipping_to_other_id(self):
        for record in self.records:
            self.responses[record.url] = HTTPFailure(
                "Solver failed: SolverUnsettled", blocked=True, permanent=True
            )
        result = self.collect(workers=1)
        self.assertTrue(result["fatal"])
        first_calls = len(self.calls)
        again = self.collect(workers=1)
        self.assertTrue(again["fatal"])
        self.assertEqual(first_calls, len(self.calls))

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
        from ..model import ParseError

        with self.assertRaisesRegex(ParseError, "upwork_project_detail_missing"):
            parser.parse(b"<html><body>Unknown page</body></html>", self.records[0].url, "detail")


if __name__ == "__main__":
    unittest.main()
