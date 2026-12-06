"""The gateway client: /v1/fetch with headers, its errors, the proxy stub and the pacing stub."""

import io
import json
import threading
import time
import unittest
from unittest.mock import patch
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
    def fetch(self, answer, url="https://www.upwork.com/jobs/~01", **options):
        opened = []

        def open_(request, timeout):
            opened.append((request.get_method(), request.full_url, json.loads(request.data)))
            if isinstance(answer, BaseException):
                raise answer
            return Answer(answer)

        with patch.object(gateway.OPENER, "open", side_effect=open_):
            return gateway.fetch(url, **options), opened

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
        self.assertEqual(
            ("POST", "http://127.0.0.1:18890/v1/fetch", {"url": "https://www.upwork.com/jobs/~01"}),
            opened[0],
        )

    def test_request_headers_and_key_go_to_the_gateway_and_206_is_a_page(self):
        response, opened = self.fetch(
            {
                "status": 206,
                "url": "https://fiverr-res.cloudinary.com/v.mp4",
                "headers": {"Content-Range": "bytes 0-2/9"},
                "content_base64": "AAEC",
            },
            "https://fiverr-res.cloudinary.com/v.mp4",
            key="k1",
            headers={"Range": "bytes=0-2"},
        )
        self.assertEqual(206, response.status)
        self.assertEqual("bytes 0-2/9", response.header("content-range"))
        self.assertEqual(
            {
                "url": "https://fiverr-res.cloudinary.com/v.mp4",
                "key": "k1",
                "headers": {"Range": "bytes=0-2"},
            },
            opened[0][2],
        )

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

    def test_503_and_no_gateway_wait_and_400_or_502_are_page_failures(self):
        for answer in (
            refusal(503, {"error": "pool_busy", "retryable": True}),
            refusal(503, {"error": "session_ended", "retryable": True}),
            urllib.error.URLError(ConnectionRefusedError()),
            TimeoutError(),
        ):
            with self.subTest(answer=answer), self.assertRaises(GatewayBusy):
                self.fetch(answer)
        for status, code in (
            (502, "attempts_exhausted"),
            (502, "request_failed:Timeout"),
            (400, "header_not_allowed:Cookie"),
        ):
            with self.subTest(code=code), self.assertRaises(HTTPFailure) as caught:
                self.fetch(refusal(status, {"error": code, "retryable": status == 502}))
            self.assertEqual("Gateway: " + code, str(caught.exception))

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


class ProxyStubTests(unittest.TestCase):
    def setUp(self):
        gateway.PROXIES.clear()

    def tearDown(self):
        gateway.PROXIES.clear()

    def test_session_proxy_is_reused_and_closed_at_exit(self):
        calls = []

        def call(method, path, payload=None, **options):
            calls.append((method, path, payload))
            if method == "POST":
                return {"session_id": "s1", "proxy_url": "http://u:p@routes:1", "expires_at": 1e12}
            return {}

        with patch.object(gateway, "call", side_effect=call):
            first = gateway.session_proxy("freelancehunt", domains=("youtube.com",), key="k")
            second = gateway.session_proxy("freelancehunt", domains=("youtube.com",), key="k")
            gateway.close_sessions()
        self.assertEqual("http://u:p@127.0.0.1:1", first)
        self.assertEqual(first, second)
        self.assertEqual(
            [
                (
                    "POST",
                    "/v1/sessions",
                    {"site": "freelancehunt", "ttl_seconds": 900, "domains": ["youtube.com"]},
                ),
                ("DELETE", "/v1/sessions/s1", None),
            ],
            calls,
        )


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
