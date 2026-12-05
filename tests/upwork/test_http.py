"""Request-only Upwork parsing, durable phase/resume and catalogue projection."""

from copy import deepcopy
import html
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup

from fl_curiosity.artifacts import read_json, write_json
from fl_curiosity.model import ParseError
from fl_curiosity.transport import HTTPFailure
from fl_curiosity.upwork import parser
from fl_curiosity.upwork.dom_parser import Catalogue
from fl_curiosity.upwork.http import collect_run
from fl_curiosity.upwork.nuxt import decode
from fl_curiosity.tests.paths import STATE_TESTS, UPWORK_FIXTURES

URL = "https://www.upwork.com/freelance-jobs/video-editing/"
FIXTURE = UPWORK_FIXTURES / "nuxt-category.sanitized.html"


def encode_root(root):
    pool = []

    def put(value):
        index = len(pool)
        pool.append(None)
        if isinstance(value, dict):
            pool[index] = {key: put(child) for key, child in value.items()}
        elif isinstance(value, list):
            pool[index] = [put(child) for child in value]
        else:
            pool[index] = value
        return index

    put(root)
    soup = BeautifulSoup(FIXTURE.read_bytes(), "html.parser")
    soup.find("script", id="__NUXT_DATA__").string = json.dumps(pool)
    return str(soup).encode()


class Transport:
    def __init__(self, responses):
        self.responses, self.calls, self.closed = responses, [], 0

    def get(self, url):
        self.calls.append(url)
        value = self.responses[url]
        if isinstance(value, Exception):
            raise value
        return value, 200, url

    def close(self):
        self.closed += 1


class HttpTests(unittest.TestCase):
    def setUp(self):
        state = STATE_TESTS
        state.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=state)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_native_next_page_anchor_preserves_records_and_query(self):
        url = parser.BASE + "/nx/search/jobs/?sort=recency&category2_uid=123&page=1"
        next_url = url.replace("page=1", "page=2")
        listing = (
            '<main><article><h2><a href="/jobs/~01">Job</a></h2>'
            '<p data-test="job-description">Brief</p></article></main>'
        )
        control = (
            '<ul data-test="pagination"><li><a data-test="next-page" '
            'aria-disabled="false" href="{}"></a></li></ul>'
        )
        original = parser.parse(listing.encode(), url)
        page = parser.parse((listing + control.format(html.escape(next_url))).encode(), url)
        self.assertEqual(original.records, page.records)
        self.assertEqual(
            [next_url], [request.url for request in page.followups if request.kind == "listing"]
        )
        disabled = control.replace('aria-disabled="false"', 'aria-disabled="true"')
        page = parser.parse((listing + disabled.format(html.escape(next_url))).encode(), url)
        self.assertEqual(original.followups, page.followups)
        for target, reason in (
            (next_url.replace("page=2", "page=3"), "upwork_pagination_not_next"),
            (next_url.replace("category2_uid=123", "category2_uid=456"), "query_changed"),
            (next_url.replace("www.upwork.com", "example.org"), "target_invalid"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(ParseError, reason):
                parser.parse((listing + control.format(html.escape(target))).encode(), url)

    def test_reference_scalars_missing_and_wrappers(self):
        value = decode(
            '[ ["ShallowReactive",1], {"zero":2,"false":3,"null":4,"missing":-1}, 0, false, null ]'
        )
        self.assertEqual(value, {"zero": 0, "false": False, "null": None})
        for text in (
            '[{"x":3}]',
            '[{"x":-2}]',
            '[["Unknown",1],{}]',
            '[{"x":0}]',
            '[{"x":1},[-1]]',
        ):
            with self.subTest(text=text), self.assertRaises(ParseError):
                decode(text)

    def test_real_server_jobs_preserve_zero_and_unknown_publication(self):
        page = parser.parse(FIXTURE.read_bytes(), URL)
        self.assertEqual(len(page.records), 2)
        self.assertEqual(len(page.followups), 2)
        first = page.records[0]
        self.assertEqual(first.id, "~022123366118143842974")
        self.assertEqual(first.data["structured"]["amount"], {"currencyCode": "USD", "amount": 0})
        self.assertIsNone(first.published_at)
        self.assertIsNone(first.data["current_terms"]["hourly_min"])
        self.assertFalse(first.data["full_catalogue_complete"])
        self.assertEqual(first.data["reported_total"], 6812)
        self.assertEqual(first.data["server_source"]["description"], first.description)

    def test_server_identity_and_appearances(self):
        soup = BeautifulSoup(FIXTURE.read_bytes(), "html.parser")
        root = decode(soup.find("script", id="__NUXT_DATA__").get_text())
        data = root["data"]["public"]
        data["jobs"].append(deepcopy(data["jobs"][0]))
        page = parser.parse(encode_root(root), URL)
        self.assertEqual(len(page.records), 2)
        self.assertEqual(
            [p["position_on_page"] for p in page.records[0].data["server_appearances"]], [1, 3]
        )
        data["jobs"][0]["ciphertext"] = "~0999"
        with self.assertRaisesRegex(ParseError, "identity_mismatch"):
            parser.parse(encode_root(root), URL)
        data["jobs"][0]["ciphertext"] = page.records[0].id
        data["skillRoute"]["params"]["skill"] = "different"
        with self.assertRaisesRegex(ParseError, "skill_mismatch"):
            parser.parse(encode_root(root), URL)

    def test_full_visible_detail_uses_the_same_normalizer_without_browser(self):
        run = UPWORK_FIXTURES / "runs/slow-2026-09-25T14-56-44-126Z"
        item = read_json(run / "queue.json")["items"][0]
        capture = read_json(run / item["raw_file"])
        body = (
            "<main><h1>"
            + html.escape(capture["title"])
            + "</h1>"
            + "".join(
                "<div>" + html.escape(line) + "</div>" for line in capture["main_text"].splitlines()
            )
            + "</main>"
        ).encode()
        record = parser.parse(body, capture["url"], "detail").records[0]
        original = parser.parse_dom_detail(capture)
        self.assertEqual(record.data["normalized"]["client"], original["client"])
        self.assertEqual(record.data["normalized"]["activity"], original["activity"])
        self.assertEqual(record.data["normalized"]["current_terms"], original["current_terms"])
        self.assertFalse(record.data["normalized"]["capture_completeness"]["expansion_finished"])

    def test_discovery_detail_resume_and_catalogue_replay_without_browser(self):
        directory = self.root / "run"
        catalogue = Catalogue(self.root / "catalogue.sqlite")
        self.addCleanup(catalogue.db.close)
        first = Transport({URL: FIXTURE.read_bytes()})
        discovery = collect_run(
            directory,
            [URL],
            transport=first,
            catalogue=catalogue,
            max_requests=1,
            pause=0,
            phase="discovery",
        )
        self.assertTrue(discovery["phase_complete"])
        self.assertFalse(discovery["complete"])
        self.assertEqual(first.calls, [URL])
        self.assertEqual(first.closed, 1)
        page = parser.parse(FIXTURE.read_bytes(), URL)
        details = {}
        for record, request in zip(page.records, page.followups):
            native = {
                "@type": "JobPosting",
                "url": request.url,
                "title": record.title,
                "description": record.description,
            }
            details[request.url] = (
                "<main><h1>"
                + record.title
                + '</h1></main><script type="application/ld+json">'
                + json.dumps(native)
                + "</script>"
            ).encode()
        second = Transport(details)
        completed = collect_run(
            directory,
            [URL],
            transport=second,
            catalogue=catalogue,
            max_requests=2,
            pause=0,
            phase="details",
        )
        self.assertTrue(completed["complete"])
        self.assertTrue(completed["phase_complete"])
        self.assertEqual(len(second.calls), 2)
        count = catalogue.db.execute("SELECT count(*) FROM observations").fetchone()[0]
        self.assertEqual(count, 4)
        replay = Transport({})
        result = collect_run(
            directory, [URL], transport=replay, catalogue=catalogue, max_requests=3, pause=0
        )
        self.assertEqual(result["requests_this_invocation"], 0)
        self.assertEqual(replay.calls, [])
        self.assertEqual(
            catalogue.db.execute("SELECT count(*) FROM observations").fetchone()[0], count
        )
        methods = {
            json.loads(row[0])["provenance"]["method"]
            for row in catalogue.db.execute("SELECT payload FROM observations")
        }
        self.assertEqual(methods, {"hub_http"})

    def test_blocked_is_not_empty_success_and_saved_body_remains(self):
        transport = Transport(
            {
                URL: HTTPFailure(
                    "Browser challenge",
                    body=b"blocked",
                    status_code=403,
                    blocked=True,
                    permanent=True,
                )
            }
        )
        result = collect_run(self.root / "run", [URL], transport=transport, max_requests=1, pause=0)
        self.assertFalse(result["phase_complete"])
        self.assertEqual(result["runs"][0]["status"], "blocked")
        self.assertEqual(result["runs"][0]["observed_records"], 0)

    def test_legacy_run_and_changed_source_are_not_silently_resumed(self):
        directory = self.root / "old"
        write_json(directory / "queue.json", {"schema_version": 2})
        with self.assertRaisesRegex(ValueError, "legacy_run_requires_import"):
            collect_run(directory, [URL], transport=Transport({}), pause=0)
        directory = self.root / "new"
        collect_run(
            directory,
            [URL],
            transport=Transport({URL: FIXTURE.read_bytes()}),
            phase="discovery",
            max_requests=1,
            pause=0,
        )
        before = (directory / "http-run.json").read_bytes()
        with self.assertRaisesRegex(ValueError, "http_resume_config_mismatch"):
            collect_run(
                directory, [parser.start_url("different")], transport=Transport({}), pause=0
            )
        self.assertEqual((directory / "http-run.json").read_bytes(), before)

    def test_details_before_discovery_is_not_false_completion(self):
        transport = Transport({})
        result = collect_run(
            self.root / "run", [URL], transport=transport, phase="details", max_requests=1, pause=0
        )
        self.assertFalse(result["phase_complete"])
        self.assertEqual(transport.calls, [])

    def test_explicit_run_identity_cannot_change_source(self):
        from fl_curiosity.store import Store

        store = Store(self.root / "queue.sqlite")
        self.addCleanup(store.close)
        run = store.start("upwork", URL)
        with self.assertRaisesRegex(ValueError, "run_identity_mismatch"):
            store.start("upwork", parser.start_url("different"), run_id=run)

    def test_interval_is_durable_across_short_invocations(self):
        current = [1000.0]
        delays = []

        def sleep(seconds):
            delays.append(seconds)
            current[0] += seconds

        options = {"pause": 15, "clock": lambda: current[0], "sleep": sleep, "max_requests": 1}
        directory = self.root / "paced"
        collect_run(
            directory,
            [URL],
            transport=Transport({URL: FIXTURE.read_bytes()}),
            phase="discovery",
            **options,
        )
        current[0] += 1
        request = parser.parse(FIXTURE.read_bytes(), URL).followups[0]
        failure = HTTPFailure(
            "challenge", body=b"blocked", status_code=403, blocked=True, permanent=True
        )
        collect_run(
            directory,
            [URL],
            transport=Transport({request.url: failure}),
            phase="details",
            **options,
        )
        self.assertEqual(delays, [14.0])
        self.assertEqual(read_json(directory / "http-run.json")["last_request_at"], 1015.0)

    def test_stop_after_counts_details_and_limit_caps_selected_ids(self):
        page = parser.parse(FIXTURE.read_bytes(), URL)
        record, request = page.records[0], page.followups[0]
        native = {
            "@type": "JobPosting",
            "title": record.title,
            "description": record.description,
            "url": request.url,
        }
        body = ('<script type="application/ld+json">' + json.dumps(native) + "</script>").encode()
        transport = Transport({URL: FIXTURE.read_bytes(), request.url: body})
        result = collect_run(
            self.root / "limited",
            [URL],
            transport=transport,
            pause=0,
            max_requests=10,
            item_limit=1,
            stop_after=1,
        )
        self.assertEqual(result["requests_this_invocation"], 2)
        self.assertEqual(result["details_this_invocation"], 1)
        self.assertEqual(result["selected_ids"], [record.id])
        self.assertEqual(result["stop_reason"], "detail_capture_limit")

    def test_claim_covers_pause_and_full_request_deadline(self):
        from fl_curiosity.store import Store

        claim = Store.claim
        seconds = []

        def owned(store, *args, **options):
            seconds.append(options["seconds"])
            return claim(store, *args, **options)

        with patch.object(Store, "claim", owned):
            collect_run(
                self.root / "slow",
                [URL],
                transport=Transport({URL: FIXTURE.read_bytes()}),
                pause=120,
                max_requests=1,
            )
        self.assertGreaterEqual(seconds[0], 120 + 70)

    def test_routes_keep_each_card_but_acquire_shared_detail_once(self):
        sources = [parser.start_url("video"), parser.start_url("editing")]
        detail = "https://www.upwork.com/jobs/~01"
        listing = b'<main><article><h2><a href="/jobs/~01">Job</a></h2><p data-test="job-description">Brief</p></article></main>'
        native = {"@type": "JobPosting", "title": "Job", "description": "Brief", "url": detail}
        body = ('<script type="application/ld+json">' + json.dumps(native) + "</script>").encode()
        transport = Transport({sources[0]: listing, sources[1]: listing, detail: body})
        result = collect_run(
            self.root / "routes",
            sources,
            transport=transport,
            item_limit=1,
            max_requests=10,
            pause=0,
        )
        self.assertEqual(transport.calls.count(detail), 1)
        self.assertEqual(result["details_this_invocation"], 1)
        self.assertEqual([r["observed_records"] for r in result["runs"]], [1, 1])

    def test_cli_collection_uses_http_not_node(self):
        from fl_curiosity.upwork.upwork import main

        result = {"phase_complete": True}
        with (
            patch(
                "fl_curiosity.upwork.upwork.run_browser", side_effect=AssertionError("No browser")
            ),
            patch("fl_curiosity.upwork.http.collect_run", return_value=result) as collect,
        ):
            with self.assertRaises(SystemExit) as stopped:
                main(
                    [
                        "collect",
                        "--run",
                        str(self.root / "run"),
                        "--db",
                        str(self.root / "catalogue.sqlite"),
                        "--output",
                        str(self.root / "export"),
                        "--query",
                        "category:video-editing",
                        "--max-requests",
                        "1",
                    ]
                )
        self.assertEqual(stopped.exception.code, 0)
        self.assertEqual(collect.call_args.args[1], [URL])


if __name__ == "__main__":
    unittest.main()
