"""Upwork site adapter: private listings, foreign redirects and exact public reasons."""

import unittest
from unittest.mock import patch

from fl_curiosity.gateway import GatewayBusy, HTTPFailure
from fl_curiosity.model import ParseError
from fl_curiosity.tests.fake import response
from fl_curiosity.upwork import fetch, parser
from fl_curiosity.upwork.observations import safe_reason
from fl_curiosity.upwork.watch import SOURCE

JOB = "https://www.upwork.com/jobs/~01"
PRIVATE = (
    b'<title>Upwork</title><div class="unavailable-reason">'
    b'<div class="reason-text"><h4>This job is a private listing.</h4></div></div>'
)


class FetchTests(unittest.TestCase):
    def setUp(self):
        pace = patch.object(fetch.PACE, "wait", lambda: None)
        pace.start()
        self.addCleanup(pace.stop)

    def test_private_listing_403_is_a_final_job_answer(self):
        original = HTTPFailure("HTTP 403", body=PRIVATE, status_code=403)
        with patch.object(fetch, "fetch", side_effect=original):
            with self.assertRaisesRegex(HTTPFailure, "^upwork_job_private_listing$") as caught:
                fetch.get(JOB)
        self.assertEqual(PRIVATE, caught.exception.body)
        self.assertIn(parser.JOB_PRIVATE, parser.GONE_ERRORS)
        self.assertEqual("upwork_job_private_listing", safe_reason(caught.exception))
        with self.assertRaisesRegex(ParseError, "^upwork_job_private_listing$"):
            parser.parse(PRIVATE, JOB, "detail")
        self.assertFalse(parser.private_listing(PRIVATE, SOURCE))
        self.assertFalse(parser.private_listing(b"<h4>This job is a private listing.</h4>", JOB))

    def test_other_403_stays_an_ordinary_http_failure(self):
        original = HTTPFailure("HTTP 403", body=b"<title>Denied</title>", status_code=403)
        with patch.object(fetch, "fetch", side_effect=original):
            with self.assertRaisesRegex(HTTPFailure, "^HTTP 403$") as caught:
                fetch.get(JOB)
        self.assertEqual("http_403", safe_reason(caught.exception))

    def test_redirect_outside_upwork_is_refused(self):
        moved = response(b"<html></html>", 200, "https://example.com/elsewhere")
        with patch.object(fetch, "fetch", return_value=moved):
            with self.assertRaisesRegex(HTTPFailure, "^Redirect outside Upwork$") as caught:
                fetch.get(JOB)
        self.assertEqual("redirect_outside_site", safe_reason(caught.exception))

    def test_upwork_page_passes_through(self):
        page = response(b"<html></html>", 200, JOB)
        with patch.object(fetch, "fetch", return_value=page):
            self.assertIs(page, fetch.get(JOB))

    def test_public_reasons_never_carry_server_text(self):
        self.assertEqual("gateway_busy", safe_reason(GatewayBusy("pool_busy")))
        self.assertEqual("browser_challenge", safe_reason(HTTPFailure("Browser challenge")))
        self.assertEqual("http_failure", safe_reason(HTTPFailure("secret server text")))
        self.assertEqual("request_or_task_failed", safe_reason(RuntimeError("secret")))


if __name__ == "__main__":
    unittest.main()
