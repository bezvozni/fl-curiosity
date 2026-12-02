import copy
from contextlib import redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import sys
import tempfile
from threading import Event
import unittest
from unittest.mock import patch, Mock
from fl_parsing.fiverr import fiverr_search as search
from fl_parsing.tests.fiverr.test_fiverr_search import html


class MinimalTests(unittest.TestCase):
    def gig(self):
        return {
            "gig_id": 123,
            "gig_url": "/editor/edit-video",
            "title": "Full title",
            "seller_name": "editor",
        }

    def config(self):
        return {
            "query": "video editing",
            "max_pages": 3,
            "workers": 2,
            "attempts": 2,
            "country": "us",
            "session_number": 1,
            "timeout": 10,
            "safety_pages": 10,
            "field_profile": "minimal-v1",
        }

    def test_each_required_field_missing_or_invalid_stops(self):
        for key in self.gig():
            for kind in ("missing", "null", "wrong_type"):
                with self.subTest(key=key, kind=kind):
                    g = self.gig()
                    if kind == "missing":
                        del g[key]
                    else:
                        g[key] = None if kind == "null" else ([] if key != "gig_id" else True)
                    with self.assertRaisesRegex(
                        search.PageError, "field:listings\\[0\\].gigs\\[0\\]." + key
                    ):
                        search.parse_page(html(gigs=[g]), "video editing", 1)

    def test_no_optional_field_needed_and_export_has_six_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = search.parse_page(html(gigs=[self.gig()]), "video editing", 1)
            cfg = self.config()
            cfg["max_pages"] = 1
            rows, status = search.save_outputs(Path(tmp), cfg, {1: page}, "user_limit", True)
            self.assertEqual(set(rows[0]), set(search.MINIMAL_FIELDS))
            self.assertEqual(rows[0]["details_url"], "https://www.fiverr.com/editor/edit-video")
            self.assertTrue(status["complete"])

    def test_schema_error_does_not_retry_and_preserves_raw_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            g = self.gig()
            del g["title"]
            response = Mock(status_code=200, headers={}, text=html(gigs=[g]))
            response.content = response.text.encode()
            with patch.object(search, "request_page", return_value=response) as get:
                result = search.fetch_page("video editing", 1, self.config(), "SECRET", Path(tmp))
            self.assertFalse(result["ok"])
            self.assertEqual(get.call_count, 1)
            self.assertIn("title", result["error"])
            self.assertEqual(len(list((Path(tmp) / "responses").glob("*.html"))), 1)
            self.assertFalse((Path(tmp) / "pages" / "00001.json").exists())

    def test_raw_mode_never_calls_parser(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self.config()
            config["raw_only"] = True
            response = Mock(
                status_code=200, headers={}, text="<html>debug unexpected layout</html>"
            )
            response.content = response.text.encode()
            with (
                patch.object(search, "request_page", return_value=response),
                patch.object(search, "parse_page", side_effect=AssertionError("must not parse")),
            ):
                result = search.fetch_page("video editing", 1, config, "SECRET", Path(tmp))
            self.assertTrue(result["ok"])
            self.assertEqual(Path(result["raw_file"]).read_text(encoding="utf-8"), response.text)

    def test_failure_is_json_error_exit_two_not_successful_partial_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            g = self.gig()
            del g["gig_url"]
            response = Mock(status_code=200, headers={}, text=html(gigs=[g]))
            response.content = response.text.encode()
            args = [
                "fiverr_search.py",
                "video editing",
                "--max-pages",
                "1",
                "--storage",
                str(root / "runs"),
                "--database",
                str(root / "db.sqlite"),
                "--output",
                str(root / "output.json"),
            ]
            out = io.StringIO()
            with (
                patch.object(sys, "argv", args),
                patch.object(search, "load_provider_credential", return_value="SECRET"),
                patch.object(search, "request_page", return_value=response),
                redirect_stdout(out),
                redirect_stderr(io.StringIO()),
            ):
                rc = search.main()
            self.assertEqual(rc, 2)
            data = json.loads(out.getvalue())
            self.assertEqual(data["error"], "incomplete_search")
            self.assertIn("gig_url", data["errors"][0]["error"])
            self.assertFalse((root / "output.json").exists())

    def test_failed_speculative_page_is_not_hidden_by_end_signal(self):
        with tempfile.TemporaryDirectory() as tmp:

            def fetch(q, p, c, k, r):
                if p == 3:
                    return {
                        "ok": False,
                        "page": p,
                        "error": "missing_field:listings[0].gigs[0].title",
                    }
                g = self.gig()
                g["gig_id"] = p
                return {
                    "ok": True,
                    "page": p,
                    "data": search.parse_page(html(page=p, more=p == 1, gigs=[g]), q, p),
                }

            rows, status = search.collect(self.config(), "", Path(tmp), fetch)
            self.assertFalse(status["complete"])
            self.assertEqual(status["stop_reason"], "page_failed")

    def test_unknown_field_stays_in_archive_not_export(self):
        g = self.gig()
        g["future_field"] = {"x": 7}
        data = search.parse_page(html(gigs=[g]), "video editing", 1)
        self.assertEqual(data["gigs"][0]["source"]["future_field"], {"x": 7})
        self.assertNotIn("future_field", data["gigs"][0])

    def test_cancelled_retry_does_not_issue_another_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self.config()
            cfg["_stop_event"] = Event()

            def fail(*args, **kwargs):
                cfg["_stop_event"].set()
                raise search.requests.ConnectionError()

            with patch.object(search, "request_page", side_effect=fail) as get:
                result = search.fetch_page("video editing", 1, cfg, "SECRET", Path(tmp))
            self.assertFalse(result["ok"])
            self.assertEqual(get.call_count, 1)


if __name__ == "__main__":
    unittest.main()
