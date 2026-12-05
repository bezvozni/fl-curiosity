"""HTTP shot seams against retained real HTML and native review JSON; no network."""

from copy import deepcopy
from contextlib import contextmanager, redirect_stdout
import io
import html
import json
from pathlib import Path
import time
import tempfile
import unittest
from unittest.mock import patch
from bs4 import BeautifulSoup

from fl_curiosity.files import IncompleteFile
from fl_curiosity.model import BlockedError, ParseError
from fl_curiosity.transport import HTTPFailure
from fl_curiosity.freelancehunt.internals.http import fetch_session
from fl_curiosity.freelancehunt.parsing.employer import parse_employer
from fl_curiosity.freelancehunt.parsing.freelancer import parse_freelancer
from fl_curiosity.freelancehunt.parsing.project import parse_project
from fl_curiosity.freelancehunt.parsing.showcase import parse_showcase
from fl_curiosity.freelancehunt.fetch.employer import prepare_employer
from fl_curiosity.freelancehunt.fetch.freelancer import prepare_freelancer
from fl_curiosity.freelancehunt.fetch.showcase import prepare_portfolio
from fl_curiosity.tests.paths import FREELANCEHUNT_FIXTURES, STATE_TESTS

DATA = FREELANCEHUNT_FIXTURES / "data"


def saved(name):
    return json.loads((DATA / name).read_text(encoding="utf-8"))


class Transport:
    def __init__(self, responses):
        self.responses, self.calls = responses, []
        self.route = {
            "lease_id": "one-lease",
            "local_proxy_url": "http://fake:password@127.0.0.1:18888",
        }
        self.deadline = time.monotonic() + 3600
        self.timeout, self.max_body_bytes, self.last_headers = 35, 16777216, {}
        self.closed = 0
        self.request_headers = []

    def get(self, url, **options):
        self.calls.append((url, self.max_body_bytes, self.route["lease_id"]))
        self.request_headers.append(options.get("headers"))
        value = self.responses[url]
        if isinstance(value, Exception):
            raise value
        body, status, headers, effective = value
        self.last_headers = headers
        return body, status, effective or url

    def close(self):
        self.closed += 1


def response(body, status=200, headers=None, effective=None):
    if isinstance(body, (dict, list)):
        body = json.dumps(body).encode()
    elif isinstance(body, str):
        body = body.encode()
    return body, status, headers or {"content-type": "text/html"}, effective


def profile(name):
    data = saved(name)
    body = (
        '<html><main><div class="profile-details"><span class="name"><a href="'
        + html.escape(data["url"], quote=True)
        + '">Profile</a></span></div>'
    )
    body += '<script type="application/ld+json">' + json.dumps(data["profile_json"]) + "</script>"
    body += (
        '<div data-vue-component="ReviewsApp" data-props="'
        + html.escape(json.dumps(data["reviews_config"]), quote=True)
        + '"></div></main></html>'
    )
    from urllib.parse import urlsplit

    path = urlsplit(data["url"]).path
    prefix = next(
        (
            "/" + language
            for language in ("ua", "ru", "en")
            if path.startswith("/" + language + "/")
        ),
        "",
    )
    base = (
        "https://freelancehunt.com"
        + prefix
        + "/profile/dofetchreviews/about/"
        + data["reviews_config"]["profileType"]
        + "/profile/"
        + str(data["profile_id"])
    )
    return data, body, base


class HTTPTests(unittest.TestCase):
    def test_raw_preserves_accepted_challenge_evidence_without_sharing_transport_state(self):
        url = "https://freelancehunt.com/employer/test.html"
        transport = Transport({url: response("<html><main>Profile</main></html>")})
        proof = {"same_lease": True, "challenge_http_status": 403, "accepted_http_status": 200}
        transport.challenge_acceptance = deepcopy(proof)
        with fetch_session(transport=transport) as fetch:
            raw = fetch(url)
        transport.challenge_acceptance["accepted_http_status"] = 403
        self.assertEqual(raw["interaction"]["challenge_acceptance"], proof)

    def test_real_project_and_current_paginate_use_one_transport(self):
        source = saved("project-category-raw.json")
        other = source["url"].replace("/ua/", "/en/")
        transport = Transport(
            {source["url"]: response(source["html"]), other: response(source["html"])}
        )
        with fetch_session(transport=transport) as fetch:
            with self.assertRaises(RuntimeError):
                fetch.paginate(source["url"])
            raw = fetch(source["url"], ready="h1.assignment-title")
            self.assertIs(fetch.current(), raw)
            parsed = parse_project(raw)
            self.assertEqual(parsed["project_id"], 1657908)
            self.assertEqual(parsed["bids"]["collected_count"], 9)
            self.assertEqual(parsed["bids"]["advertised_count"], 23)
            self.assertFalse(parsed["bids"]["complete"])
            next_raw = fetch.paginate(other, ready="h1.assignment-title")
            self.assertIs(fetch.current(), next_raw)
            self.assertFalse(raw["interaction"]["browser_prepare_executed"])
        self.assertEqual(transport.closed, 1)
        self.assertEqual({r[2] for r in transport.calls}, {"one-lease"})

    def test_actual_employer_review_json_reaches_existing_parser(self):
        data, body, endpoint = profile("employer-data.json")
        native = data["review_pages"][0]["data"]
        transport = Transport(
            {
                data["url"]: response(body),
                endpoint
                + "?page=1": response(native, headers={"content-type": "application/json"}),
            }
        )
        with fetch_session(transport=transport) as fetch:
            raw = fetch(data["url"], ready=".profile-details .name", prepare=prepare_employer)
            self.assertTrue(raw["load"]["complete"])
            self.assertEqual(json.loads(raw["responses"][0]["body"]), native)
            parsed = parse_employer(raw)
            self.assertEqual(parsed["reviews"]["collected_count"], 20)
            self.assertTrue(parsed["reviews"]["complete"])
            self.assertIs(fetch.spec(prepare_employer), raw)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(
            transport.request_headers[1],
            {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"},
        )

    def test_no_review_block_and_no_rating_is_inferred_empty(self):
        for name, parse, prepare in (
            ("employer-data.json", parse_employer, prepare_employer),
            ("freelancer-data.json", parse_freelancer, prepare_freelancer),
        ):
            for rating, block, tab, expected in (
                ("-", False, False, True),
                ("4.5", False, False, False),
                ("-", True, False, False),
                ("-", False, True, False),
                (None, False, False, False),
            ):
                with self.subTest(name=name, rating=rating, block=block, tab=tab):
                    data, body, _ = profile(name)
                    soup = BeautifulSoup(body, "html.parser")
                    selector = (
                        '[data-vue-component="ReviewsApp"],#tab-reviews,[href="#tab-reviews"]'
                    )
                    for node in soup.select(selector) + soup.select(".stats-cell"):
                        node.decompose()
                    main = soup.select_one("main")
                    parts = (
                        [] if rating is None else [f'<div class="stats-cell">Оценка {rating}</div>']
                    )
                    if block:
                        parts.append('<div data-vue-component="ReviewsApp" data-props="{}"></div>')
                    if tab:
                        parts.append('<div id="tab-reviews"></div>')
                    main.append(BeautifulSoup("".join(parts), "html.parser"))
                    transport = Transport({data["url"]: response(str(soup).encode())})
                    with fetch_session(transport=transport) as fetch:
                        raw = fetch(data["url"], prepare=prepare)
                    reviews = parse(raw)["reviews"]
                    self.assertIs(reviews["complete"], expected)
                    self.assertIs(reviews.get("inferred") is True, expected)
                    issue = "missing_or_ambiguous_review_config"
                    if expected:
                        self.assertEqual((reviews["advertised_count"], reviews["items"]), (0, []))
                        self.assertNotIn(issue, raw["load"]["issues"])
                    else:
                        self.assertTrue(raw["load"]["issues"])

    def test_review_page_one_canonical_redirect_is_allowed_with_xhr(self):
        data, body, endpoint = profile("employer-data.json")
        native = data["review_pages"][0]["data"]
        transport = Transport(
            {
                data["url"]: response(body),
                endpoint
                + "?page=1": response(
                    native, headers={"content-type": "application/json"}, effective=endpoint
                ),
            }
        )
        with fetch_session(transport=transport) as fetch:
            raw = fetch(data["url"], prepare=prepare_employer)
            self.assertTrue(parse_employer(raw)["reviews"]["complete"])

    def test_actual_freelancer_reviews_preserve_portfolio_uncertainty(self):
        data, body, endpoint = profile("freelancer-data.json")
        transport = Transport(
            {
                data["url"]: response(body),
                endpoint + "?page=1": response(data["review_pages"][0]["data"]),
            }
        )
        with fetch_session(transport=transport) as fetch:
            raw = fetch(data["url"], prepare=prepare_freelancer)
            parsed = parse_freelancer(raw)
        self.assertEqual(parsed["reviews"]["collected_count"], 10)
        self.assertTrue(parsed["reviews"]["complete"])
        self.assertFalse(parsed["portfolio"]["complete"])

    def test_review_pagination_owner_counts_and_repeated_pages(self):
        data, body, endpoint = profile("employer-data.json")
        native = data["review_pages"][0]["data"]
        first = {**native, "pageCount": 2, "items": native["items"][:10]}
        second = {**native, "pageCount": 2, "items": native["items"][10:]}
        variants = [
            ("", second),
            ("reviews_changed_during_collection", {**second, "totalItemCount": 21}),
            ("review_pages_overlap", first),
            ("review_response_not_json", b"{broken"),
        ]
        wrong = deepcopy(second)
        wrong["items"][0]["employer"]["id"] = data["profile_id"] + 1
        variants.append(("review_item_identity_invalid", wrong))
        for issue, next_page in variants:
            with self.subTest(issue=issue):
                transport = Transport(
                    {
                        data["url"]: response(body),
                        endpoint + "?page=1": response(first),
                        endpoint + "?page=2": response(next_page),
                    }
                )
                with fetch_session(transport=transport) as fetch:
                    raw = fetch(data["url"], prepare=prepare_employer)
                self.assertEqual(len(transport.calls), 3)
                if issue:
                    self.assertIn(issue, raw["load"]["issues"])
                    self.assertFalse(raw["load"]["complete"])
                else:
                    self.assertTrue(raw["load"]["complete"])
                    self.assertTrue(parse_employer(raw)["reviews"]["complete"])

    def test_review_limit_filtered_requests_and_403_are_not_complete(self):
        data, body, endpoint = profile("employer-data.json")
        native = {**data["review_pages"][0]["data"], "pageCount": 2}
        transport = Transport({data["url"]: response(body), endpoint + "?page=1": response(native)})
        with fetch_session(transport=transport, max_review_pages=1) as fetch:
            raw = fetch(data["url"], prepare=prepare_employer)
        self.assertFalse(raw["load"]["complete"])
        self.assertIn("review_collection_limit", raw["load"]["issues"])
        transport = Transport({data["url"]: response(body)})
        with fetch_session(transport=transport) as fetch:
            raw = fetch(data["url"], prepare=prepare_employer, select_request=lambda _: False)
        self.assertIn("review_request_filtered", raw["load"]["issues"])
        transport = Transport(
            {
                data["url"]: response(body),
                endpoint
                + "?page=1": HTTPFailure(
                    "HTTP 403", body=b"<html>Denied</html>", status_code=403, blocked=True
                ),
            }
        )
        with fetch_session(transport=transport) as fetch:
            raw = fetch(data["url"], prepare=prepare_employer)
        self.assertFalse(raw["load"]["complete"])
        self.assertEqual(raw["responses"][0]["status"], 403)

    def test_review_endpoint_redirect_cannot_change_profile(self):
        data, body, endpoint = profile("employer-data.json")
        transport = Transport(
            {
                data["url"]: response(body),
                endpoint
                + "?page=1": response(
                    data["review_pages"][0]["data"], effective=endpoint + "9?page=1"
                ),
            }
        )
        with fetch_session(transport=transport) as fetch:
            raw = fetch(data["url"], prepare=prepare_employer)
        self.assertIn("review_response_identity_changed", raw["load"]["issues"])

    def test_missing_profile_config_never_guesses_a_review_endpoint(self):
        data, body, endpoint = profile("employer-data.json")
        transport = Transport({data["url"]: response(body.replace("profileId", "unknownId"))})
        with fetch_session(transport=transport) as fetch:
            raw = fetch(data["url"], prepare=prepare_employer)
        self.assertEqual(len(transport.calls), 1)
        self.assertIn("review_profile_identity_invalid", raw["load"]["issues"])

    def test_review_network_error_keeps_partial_document_and_no_secret(self):
        data, body, endpoint = profile("employer-data.json")
        transport = Transport(
            {
                data["url"]: response(body),
                endpoint + "?page=1": OSError("http://private:password@proxy"),
            }
        )
        with fetch_session(transport=transport) as fetch:
            raw = fetch(data["url"], prepare=prepare_employer)
        self.assertEqual(raw["html"], body)
        self.assertFalse(raw["load"]["complete"])
        self.assertIn("review_request_failed", raw["load"]["issues"])
        self.assertNotIn("password", json.dumps(raw))

    def test_real_showcase_retains_youtube_reference_without_running_it(self):
        source = saved("portfolio-youtube-raw.json")
        transport = Transport({source["url"]: response(source["html"])})
        with fetch_session(transport=transport) as fetch:
            raw = fetch(source["url"], prepare=prepare_portfolio)
            parsed = parse_showcase(raw)
        self.assertEqual(parsed["source_id"], 2030495)
        self.assertEqual(parsed["files"][0]["provider"], "youtube")
        self.assertNotIn("downloads", parsed)
        self.assertEqual(len(transport.calls), 1)

    def test_unknown_prepare_blob_and_readiness_stay_unresolved(self):
        url = "https://freelancehunt.com/project/example/1.html"
        transport = Transport({url: response('<main><video src="blob:unfinished"></video></main>')})

        def unsupported(*args):
            self.fail("Browser callback executed")

        with fetch_session(transport=transport) as fetch:
            raw = fetch(url, ready="h1", prepare=unsupported)
        self.assertFalse(raw["load"]["complete"])
        self.assertIn("unsupported_http_prepare", raw["load"]["issues"])
        self.assertIn("dynamic_media_source_unresolved", raw["load"]["issues"])

    def test_file_same_lease_size_mime_partial_and_untrusted_redirect(self):
        url = "https://content.freelancehunt.com/project/example/file.png"
        variants = [
            (response(b"PNG!", headers={"content-type": "image/png", "content-length": "4"}), None),
            (response(b"oversized"), HTTPFailure),
            (response(b"PNG!"), IncompleteFile),
            (response(b"<html>Denied</html>"), HTTPFailure),
            (
                response(b"AB", 206, {"content-type": "video/mp4", "content-range": "bytes 0-1/4"}),
                IncompleteFile,
            ),
            (response(b"PNG!", effective="https://evil.example/file.png"), IncompleteFile),
        ]
        for reply, error in variants:
            with self.subTest(error=error):
                transport = Transport({url: reply})
                with fetch_session(transport=transport) as fetch:
                    if error:
                        with self.assertRaises(error):
                            fetch.file({"url": url}, 4)
                    else:
                        result = fetch.file({"url": url}, 4)
                        self.assertEqual(result["body"], b"PNG!")
                        self.assertEqual(result["method"], "http_same_lease")
                    self.assertEqual(transport.max_body_bytes, 16777216)
                self.assertEqual(transport.closed, 1)

    def test_youtube_uses_same_lease_proxy_with_injected_http_reader(self):
        transport = Transport({})
        calls = []

        def reader(url, **options):
            calls.append(options)
            return {"body": b"video"}

        with fetch_session(transport=transport, youtube_reader=reader) as fetch:
            self.assertEqual(
                fetch.file(
                    {"provider": "youtube", "url": "https://www.youtube.com/watch?v=W0gpJClxeQo"},
                    100,
                ),
                {"body": b"video"},
            )
        self.assertEqual(calls[0]["proxy"]["server"], "http://127.0.0.1:18888")
        self.assertEqual(calls[0]["max_bytes"], 100)
        self.assertEqual(transport.calls, [])

    def test_expiring_lease_fails_before_transport_can_rotate(self):
        transport = Transport({})
        transport.deadline = time.monotonic() + 1
        with fetch_session(transport=transport) as fetch:
            with self.assertRaisesRegex(RuntimeError, "^hub_lease_expired$"):
                fetch("https://freelancehunt.com/project/example/1.html")
        self.assertEqual(transport.calls, [])
        self.assertEqual(transport.closed, 1)

    def test_document_redirect_and_challenge_fail_closed(self):
        url = "https://freelancehunt.com/employer/example.html"
        for reply, error in [
            (
                response(
                    "<main></main>", effective="https://freelancehunt.com/employer/other.html"
                ),
                ParseError,
            ),
            (response("<title>Just a moment...</title>"), BlockedError),
        ]:
            with self.subTest(error=error):
                transport = Transport({url: reply})
                with fetch_session(transport=transport) as fetch:
                    with self.assertRaises(error):
                        fetch(url)

    def test_public_worker_uses_http_and_keeps_callbacks(self):
        from fl_curiosity.freelancehunt.internals.pool import shot_session
        from fl_curiosity.freelancehunt.parsing.project import parse_project_files
        from fl_curiosity.freelancehunt.internals.files import download_files

        raw = saved("project-category-raw.json")
        responses = {raw["url"]: response(raw["html"])}
        for asset in parse_project_files(raw)["files"]:
            responses[asset["url"]] = response(
                b"%PDF-1.4\nfixture\n%%EOF", headers={"content-type": "application/pdf"}
            )
        transport = Transport(responses)
        captures = []
        state = STATE_TESTS
        state.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=state) as temporary:
            with (
                patch(
                    "fl_curiosity.freelancehunt.legacy.browser.browser_session",
                    side_effect=AssertionError("No Chrome"),
                ),
                patch(
                    "fl_curiosity.freelancehunt.shot.download_files",
                    side_effect=lambda value, **options: download_files(
                        value, root=Path(temporary), **options
                    ),
                ),
            ):
                with shot_session(transport=transport) as collect:
                    result = collect([raw["url"]], on_raw=captures.append)
        self.assertEqual(len(result), 1)
        self.assertEqual(captures[0]["interaction"]["mode"], "http")
        self.assertEqual(transport.closed, 1)

    def test_actual_work_owner_survives_media_and_login_links(self):
        raw = saved("portfolio-youtube-raw.json")
        soup = BeautifulSoup(raw["html"], "html.parser")
        expected = soup.select_one('[itemprop="author"] [itemprop="url"]')["content"]
        self.assertEqual(parse_showcase(raw)["freelancer"]["url"], expected)

    def test_cli_archives_raw_before_writing_parsed_result(self):
        from fl_curiosity.freelancehunt.__main__ import main

        raw = saved("project-category-raw.json")

        @contextmanager
        def session(**options):
            def collect(target, **callbacks):
                callbacks["on_raw"](raw)
                return [{"project_id": 1657908}]

            yield collect

        state = STATE_TESTS
        state.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=state) as temporary:
            target = Path(temporary) / "project.json"
            with (
                patch("fl_curiosity.freelancehunt.internals.pool.shot_session", session),
                redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(main(["shot", "project", raw["url"], "--output", str(target)]), 0)
                self.assertEqual(main(["shot", "project", raw["url"], "--output", str(target)]), 0)
            files = list((target.parent / "raw").glob("*.json"))
            self.assertEqual(len(files), 1)
            self.assertEqual(json.loads(files[0].read_bytes()), raw)
            self.assertEqual(json.loads(target.read_bytes()), {"project_id": 1657908})

    def test_parallel_worker_reopens_expired_session_before_next_project(self):
        from fl_curiosity.freelancehunt.internals.pool import parallel_shots

        opened = []
        closed = []

        @contextmanager
        def session(**options):
            number = len(opened)
            opened.append(number)

            def collect(target):
                if number == 0:
                    raise RuntimeError("hub_lease_expired")
                return [{"url": target[0]}]

            try:
                yield collect
            finally:
                closed.append(number)

        with patch("fl_curiosity.freelancehunt.internals.pool.shot_session", session):
            result = list(
                parallel_shots(
                    [
                        "https://freelancehunt.com/project/test/1.html",
                        "https://freelancehunt.com/project/test/2.html",
                    ],
                    profile_ids=(0,),
                )
            )
        self.assertIn("error", result[0])
        self.assertIn("data", result[1])
        self.assertEqual(opened, [0, 1])
        self.assertEqual(closed, [0, 1])


if __name__ == "__main__":
    unittest.main()
