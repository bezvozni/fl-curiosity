"""Upwork site adapter: private listings, foreign redirects and exact public reasons."""

import unittest
from unittest.mock import patch

from fl_curiosity.gateway import HTTPFailure
from fl_curiosity.model import ParseError
from fl_curiosity.tests.fake import response
from fl_curiosity.upwork import fetch, parser
from fl_curiosity.upwork.kinds.head import SOURCE
from fl_curiosity.upwork.kinds import job

JOB = "https://www.upwork.com/jobs/~01"
PRIVATE = (
    b'<title>Upwork</title><div class="unavailable-reason">'
    b'<div class="reason-text"><h4>This job is a private listing.</h4></div></div>'
)


class FetchTests(unittest.TestCase):
    def test_private_listing_403_is_the_job_page(self):
        original = HTTPFailure("HTTP 403", body=PRIVATE, status_code=403)
        with patch.object(fetch, "fetch", side_effect=original):
            page = fetch.get(JOB)
        self.assertEqual((403, PRIVATE), (page.status, page.body))
        self.assertEqual("private", job.parse(page.body, JOB)["availability"])
        with self.assertRaisesRegex(ParseError, "^upwork_job_private_listing$"):
            parser.parse(PRIVATE, JOB, "detail")
        self.assertFalse(parser.private_listing(PRIVATE, SOURCE))
        self.assertFalse(parser.private_listing(b"<h4>This job is a private listing.</h4>", JOB))

    def test_other_403_stays_an_ordinary_http_failure(self):
        original = HTTPFailure("HTTP 403", body=b"<title>Denied</title>", status_code=403)
        with patch.object(fetch, "fetch", side_effect=original):
            with self.assertRaisesRegex(HTTPFailure, "^HTTP 403$"):
                fetch.get(JOB)

    def test_redirect_outside_upwork_is_refused(self):
        moved = response(b"<html></html>", 200, "https://example.com/elsewhere")
        with patch.object(fetch, "fetch", return_value=moved):
            with self.assertRaisesRegex(HTTPFailure, "^Redirect outside Upwork$"):
                fetch.get(JOB)

    def test_upwork_page_passes_through(self):
        page = response(b"<html></html>", 200, JOB)
        with patch.object(fetch, "fetch", return_value=page):
            self.assertIs(page, fetch.get(JOB))


if __name__ == "__main__":
    unittest.main()
