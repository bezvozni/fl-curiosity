"""The gateway client: /v1/fetch, its errors, the header/foreign-host stub and the pacing stub."""

import base64
import io
import json
import threading
import time
import unittest
from unittest.mock import Mock, patch
import urllib.error

from fl_curiosity import gateway
from fl_curiosity.gateway import GatewayBusy, HTTPFailure, Pace


class Answer:
    def __init__(self, value):
        self.raw = json.dumps(value).encode()

    def read(self, *args):
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def refusal(status, value):
    return urllib.error.HTTPError(
        "http://127.0.0.1:18890/v1/fetch", status, "x", {}, io.BytesIO(json.dumps(value).encode())
    )


class FetchTests(unittest.TestCase):
    def fetch(self, answer, url="https://www.upwork.com/jobs/~01"):
        opened = []

        def open_(request, timeout):
            opened.append(request.full_url)
            if isinstance(answer, BaseException):
                raise answer
            return Answer(answer)

        with patch.object(gateway.OPENER, "open", side_effect=open_):
            return gateway.fetch(url), opened

    def test_text_page_is_a_response_with_the_gateway_route(self):
        response, opened = self.fetch(
            {
                "status": 200,
                "url": "https://www.upwork.com/jobs/~01",
                "headers": {"Content-Type": "text/html"},
                "text": "<html>ok</html>",
                "route": "warp",
            }
        )
        self.assertEqual(b"<html>ok</html>", response.body)
        self.assertEqual("warp", response.route)
        self.assertEqual("text/html", response.header("content-type"))
        self.assertIn("/v1/fetch?url=https%3A%2F%2Fwww.upwork.com%2Fjobs%2F~01", opened[0])

    def test_binary_page_is_decoded(self):
        response, _ = self.fetch(
            {"status": 200, "url": "https://www.fiverr.com/x", "content_base64": "AAEC"}
        )
        self.assertEqual(b"\x00\x01\x02", response.body)

    def test_error_status_is_a_failure_that_keeps_the_page(self):
        with self.assertRaises(HTTPFailure) as caught:
            self.fetch({"status": 403, "url": "https://www.upwork.com/", "text": "private"})
        self.assertEqual("HTTP 403", str(caught.exception))
        self.assertEqual(403, caught.exception.status_code)
        self.assertEqual(b"private", caught.exception.body)

    def test_gateway_trouble_is_busy_and_a_final_refusal_is_a_failure(self):
        for answer in (
            refusal(503, {"error": "pool_busy"}),
            refusal(502, {"error": "attempts_exhausted", "retryable": True}),
            urllib.error.URLError(ConnectionRefusedError()),
            TimeoutError(),
        ):
            with self.subTest(answer=answer), self.assertRaises(GatewayBusy):
                self.fetch(answer)
        with self.assertRaises(HTTPFailure) as caught:
            self.fetch(refusal(400, {"error": "unknown_site", "retryable": False}))
        self.assertEqual("Gateway: unknown_site", str(caught.exception))

    def test_ready_reads_health_only(self):
        with patch.object(gateway, "call", return_value={"ok": True, "draining": False}) as call:
            self.assertTrue(gateway.ready())
        self.assertEqual(("GET", "/v1/health"), call.call_args.args)
        with patch.object(gateway, "call", return_value={"ok": True, "draining": True}):
            self.assertFalse(gateway.ready())
        with patch.object(gateway, "call", side_effect=GatewayBusy("gateway_unavailable")):
            self.assertFalse(gateway.ready())


class ProxyTests(unittest.TestCase):
    def test_docker_proxy_host_is_reached_on_loopback(self):
        with patch.dict("os.environ", {"REQUEST_GATEWAY_URL": "http://127.0.0.1:18890"}):
            self.assertEqual(
                "http://u:p@127.0.0.1:18888", gateway.local_proxy("http://u:p@routes:18888")
            )
            self.assertEqual(
                "http://u:p@127.0.0.1:18888", gateway.local_proxy("http://u:p@127.0.0.1:18888")
            )
        with patch.dict("os.environ", {"REQUEST_GATEWAY_PROXY_HOST": "10.0.0.5"}):
            self.assertEqual(
                "http://u:p@10.0.0.5:18888", gateway.local_proxy("http://u:p@routes:18888")
            )


class FakeHTTP:
    def __init__(self, answers):
        self.answers = list(answers)
        self.headers = {}
        self.cookies = Mock()
        self.calls = []

    def get(self, url, **options):
        self.calls.append((url, options))
        return self.answers.pop(0)

    def close(self):
        pass


def http_answer(status, body, headers=None, url="https://fiverr-res.cloudinary.com/v.mp4"):
    return Mock(status_code=status, content=body, url=url, headers=headers or {})


class SessionStubTests(unittest.TestCase):
    def setUp(self):
        gateway.close_sessions()

    def tearDown(self):
        gateway.SESSIONS.clear()

    def run_stub(self, answers, verdicts):
        http = FakeHTTP(answers)
        calls = []

        def call(method, path, payload=None, **options):
            calls.append((method, path, payload))
            if method == "POST" and path == "/v1/sessions":
                return {"session_id": "s1", "proxy_url": "http://u:p@routes:1", "expires_at": 1e12}
            if path.endswith("/check"):
                return verdicts.pop(0)
            return {}

        with (
            patch.object(gateway, "call", side_effect=call),
            patch("curl_cffi.requests.Session", return_value=http),
        ):
            try:
                return gateway.fetch_with_headers(
                    "fiverr",
                    "https://fiverr-res.cloudinary.com/v.mp4",
                    headers={"Range": "bytes=0-9"},
                    domains=("fiverr-res.cloudinary.com",),
                    key="test",
                )
            finally:
                self.http, self.calls = http, calls

    def test_binary_range_needs_no_check_and_sends_the_headers(self):
        response = self.run_stub(
            [http_answer(206, b"0123456789", {"Content-Type": "video/mp4"})], []
        )
        self.assertEqual(206, response.status)
        self.assertEqual({"Range": "bytes=0-9"}, self.http.calls[0][1]["headers"])
        self.assertEqual(
            {"site": "fiverr", "ttl_seconds": 900, "domains": ["fiverr-res.cloudinary.com"]},
            self.calls[0][2],
        )
        self.assertFalse([c for c in self.calls if c[1].endswith("/check")])

    def test_a_solved_page_is_asked_again_and_a_closed_session_is_busy(self):
        response = self.run_stub(
            [http_answer(403, b"challenge"), http_answer(200, b"<html>ok</html>")],
            [{"action": "continue", "reason": "solved"}, {"action": "continue"}],
        )
        self.assertEqual(b"<html>ok</html>", response.body)
        self.assertEqual(2, len(self.http.calls))
        gateway.SESSIONS.clear()
        with self.assertRaises(GatewayBusy):
            self.run_stub(
                [http_answer(403, b"blocked")],
                [{"action": "closed", "error": "route_blocked"}],
            )
        self.assertNotIn("test", gateway.SESSIONS)


class PaceTests(unittest.TestCase):
    def test_starts_are_spaced_across_threads(self):
        pace = Pace(0.05)
        starts = []

        def one():
            pace.wait()
            starts.append(time.monotonic())

        threads = [threading.Thread(target=one) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        starts.sort()
        gaps = [b - a for a, b in zip(starts, starts[1:])]
        self.assertTrue(all(gap >= 0.04 for gap in gaps), gaps)

    def test_zero_pace_never_waits(self):
        with patch("time.sleep", side_effect=AssertionError("waited")):
            Pace(0).wait()
            Pace(0).wait()


if __name__ == "__main__":
    unittest.main()
