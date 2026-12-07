"""The gateway client: /v1/fetch with headers, its three outcomes and the proxy stub."""

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from fl_curiosity import gateway
from fl_curiosity.gateway import GatewayBusy, GatewayRejected, HTTPFailure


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
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log = Path(folder.name) / "gateway-unavailable.jsonl"
        for name, value in (
            ("UNAVAILABLE_LOG", self.log),
            ("paused_until", 0.0),
            ("busy_in_row", 0),
        ):
            patcher = patch.object(gateway, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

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

    def test_page_outcome_keeps_the_site_status_and_replaced(self):
        response, _ = self.fetch(
            {
                "outcome": "page",
                "status": 200,
                "url": "https://www.upwork.com/jobs/~01",
                "text": "ok",
                "replaced": True,
            }
        )
        self.assertTrue(response.replaced)
        response, _ = self.fetch({"status": 200, "url": "https://www.upwork.com/", "text": "ok"})
        self.assertFalse(response.replaced)
        with self.assertRaises(HTTPFailure) as caught:
            self.fetch({"outcome": "page", "status": 404, "text": "gone"})
        self.assertEqual((404, b"gone"), (caught.exception.status_code, caught.exception.body))

    def test_unavailable_waits_the_gateway_retry_after_and_spends_no_attempt(self):
        cases = (
            (
                refusal(
                    503,
                    {
                        "error": "rate_limited",
                        "retryable": True,
                        "outcome": "unavailable",
                        "reason": "rate_limited",
                        "retry_after": 42,
                    },
                ),
                "rate_limited",
                42,
            ),
            (refusal(503, {"error": "pool_busy", "outcome": "unavailable"}), "pool_busy", 30),
            # An older gateway without outcome: 503 is unavailable.
            (refusal(503, {"error": "session_ended", "retryable": True}), "session_ended", 30),
            (refusal(503, {"error": "x", "retry_after": "soon"}), "x", 30),
            (urllib.error.URLError(ConnectionRefusedError()), "gateway_unavailable", 30),
            (TimeoutError(), "gateway_no_answer", 30),
        )
        for answer, code, seconds in cases:
            gateway.paused_until = 0.0
            gateway.busy_in_row = 0
            with self.subTest(code=code), self.assertRaises(GatewayBusy) as caught:
                self.fetch(answer)
            self.assertEqual(code, caught.exception.code)
            self.assertEqual(seconds, caught.exception.retry_after_seconds)

    def test_pause_without_retry_after_grows_to_five_minutes_and_resets_after_a_page(self):
        # resource_target_rejected: no session the site accepts yet, no retry_after (gateway,
        # 2026-12-07): 30 s, 60 s, 120 s, ... never longer than 5 min.
        def busy():
            return refusal(503, {"error": "resource_target_rejected", "outcome": "unavailable"})

        waits = []
        for _ in range(6):
            gateway.paused_until = 0.0
            with self.assertRaises(GatewayBusy) as caught:
                self.fetch(busy())
            waits.append(caught.exception.retry_after_seconds)
        self.assertEqual([30, 60, 120, 240, 300, 300], waits)
        gateway.paused_until = 0.0
        self.fetch({"status": 200, "url": "https://www.upwork.com/", "text": "ok"})
        with self.assertRaises(GatewayBusy) as caught:
            self.fetch(busy())
        self.assertEqual(30, caught.exception.retry_after_seconds)

    def test_workers_in_flight_during_one_outage_grow_the_pause_once(self):
        # Eight workers wait on the gateway when it goes down: their eight answers are one
        # outage, so the pause is 30 s, not 30 * 2**7 (issue #141).
        gateway.paused_until = 0.0
        gateway.busy_in_row = 0
        waits = []
        with patch.object(gateway.time, "time", return_value=1000.0):
            for _ in range(8):
                error = GatewayBusy("gateway_unavailable")
                gateway.pause(error)
                waits.append(error.retry_after_seconds)
            self.assertEqual(30, gateway.pause_left())
        self.assertEqual([30] * 8, waits)
        self.assertEqual(1, gateway.busy_in_row)

    def test_unavailable_pauses_every_worker_and_is_logged_without_url(self):
        busy = {"error": "managed_lease_too_short", "outcome": "unavailable", "retry_after": 42}
        with patch.object(gateway.time, "time", return_value=1000.0):
            with self.assertRaises(GatewayBusy):
                self.fetch(refusal(503, busy))
            self.assertEqual(42, gateway.pause_left())
            # Another worker in the pause: nothing goes to the gateway, no attempt is spent.
            with self.assertRaises(GatewayBusy) as caught:
                self.fetch(AssertionError("asked the gateway in its pause"))
            self.assertEqual(
                ("gateway_paused", 42),
                (caught.exception.code, caught.exception.retry_after_seconds),
            )
        with patch.object(gateway.time, "time", return_value=1042.0):
            self.assertEqual(0, gateway.pause_left())
            with self.assertRaises(GatewayBusy):
                self.fetch(refusal(503, {"error": "pool_busy", "outcome": "unavailable"}))
        with patch.object(gateway.time, "time", return_value=1102.0):
            gateway.paused_until = 0.0
            with self.assertRaises(GatewayBusy):
                self.fetch(TimeoutError())  # no answer: paused, but not a 503 to log
        with patch.object(gateway.time, "time", return_value=1500.0):
            with self.assertRaises(GatewayBusy):
                # A "status" inside the answer is not the gateway's HTTP code.
                self.fetch(refusal(503, {"outcome": "unavailable", "status": 400}))
        lines = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(
            [
                {
                    "error": "managed_lease_too_short",
                    "retry_after": 42,
                    "site": "www.upwork.com",
                    "http_status": 503,
                    "answer": json.dumps({**busy, "http_status": 503}),
                },
                {
                    "error": "pool_busy",
                    "retry_after": None,
                    "site": "www.upwork.com",
                    "http_status": 503,
                    "answer": '{"error": "pool_busy", "outcome": "unavailable", "http_status": 503}',
                },
                {
                    "error": "http_503",
                    "retry_after": None,
                    "site": "www.upwork.com",
                    "http_status": 503,
                    "answer": '{"outcome": "unavailable", "status": 400, "http_status": 503}',
                },
            ],
            [{k: v for k, v in line.items() if k != "at"} for line in lines],
        )
        self.assertRegex(lines[0]["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_failed_400_is_our_request_and_502_a_url_to_retry_later(self):
        with self.assertRaises(GatewayRejected) as caught:
            self.fetch(
                refusal(
                    400,
                    {
                        "error": "header_not_allowed:Cookie",
                        "retryable": False,
                        "outcome": "failed",
                    },
                )
            )
        self.assertEqual("Gateway rejected: header_not_allowed:Cookie", str(caught.exception))
        for answer in (
            {"error": "attempts_exhausted", "retryable": True, "outcome": "failed"},
            {"error": "request_failed:Timeout", "retryable": True},
        ):
            with self.subTest(answer=answer), self.assertRaises(HTTPFailure) as caught:
                self.fetch(refusal(502, answer))
            self.assertNotIsInstance(caught.exception, GatewayRejected)
            self.assertNotIsInstance(caught.exception, GatewayBusy)
            self.assertEqual("Gateway: " + answer["error"], str(caught.exception))
            self.assertEqual(0, caught.exception.status_code)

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


if __name__ == "__main__":
    unittest.main()
