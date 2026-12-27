"""Upwork site adapter: private listings, foreign redirects and exact public reasons."""

import unittest
from unittest.mock import patch

from collector.gateway import HTTPFailure
from collector.model import ParseError
from tests.fake import response
from upwork import fetch, parser
from upwork.kinds.head import SOURCE
from upwork.kinds import job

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
        self.assertFalse(job.private_listing(PRIVATE, SOURCE))
        self.assertFalse(job.private_listing(b"<h4>This job is a private listing.</h4>", JOB))

    def test_a_removed_job_sent_to_a_topic_page_is_no_longer_available(self):
        # Issue #39: /jobs/~id of a removed job answers 200 with a page of other jobs.
        for path in ("/freelance-jobs/", "/freelance-jobs/graphic-design/"):
            page = f'<link rel="canonical" href="https://www.upwork.com{path}"><main>Jobs</main>'
            self.assertEqual(
                "no_longer_available", job.parse(page.encode(), JOB)["availability"], path
            )
        # A redirect anywhere else, or to another job, stays an error.
        for path in ("/nx/find-work/", "/freelance-jobs/apply/", "/freelance-jobs/apply/A_~02/"):
            page = f'<link rel="canonical" href="https://www.upwork.com{path}"><main>Jobs</main>'
            with self.assertRaises(ParseError, msg=path):
                job.parse(page.encode(), JOB)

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
