"""The Fiverr adapter: answers it turns into failures before any parser sees them."""

import unittest
from unittest import mock

from collector.gateway import HTTPFailure, Response
from fiverr import fetch

GIG = "https://www.fiverr.com/user80906958/draw-your-dungeons-and-dragons-character"
CATEGORY = "https://www.fiverr.com/categories/graphics-design/game-art"


def answer(url):
    return Response(status=200, url=url, body=b"<html>category</html>", headers={})


class GetTests(unittest.TestCase):
    def test_a_gig_redirected_to_its_category_is_gone(self):
        """Issue #23: seen 14.12.2026; gone (410) means one attempt, no retries."""
        with mock.patch.object(fetch, "fetch", return_value=answer(CATEGORY + "?source=gig")):
            with self.assertRaises(HTTPFailure) as caught:
                fetch.get(GIG)
        self.assertEqual(caught.exception.status_code, 410)
        self.assertEqual(caught.exception.url, CATEGORY + "?source=gig")
        self.assertIsNone(caught.exception.body)

    def test_a_gig_page_and_a_category_page_are_answers(self):
        for requested, landed in ((GIG, GIG), (CATEGORY, CATEGORY), (GIG, GIG + "?x=1")):
            with mock.patch.object(fetch, "fetch", return_value=answer(landed)):
                self.assertEqual(fetch.get(requested).url, landed)

    def test_a_redirect_outside_fiverr_still_fails_as_before(self):
        with mock.patch.object(fetch, "fetch", return_value=answer("https://example.com/")):
            with self.assertRaises(HTTPFailure) as caught:
                fetch.get(GIG)
        self.assertEqual(caught.exception.status_code, 302)


if __name__ == "__main__":
    unittest.main()
