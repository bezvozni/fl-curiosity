"""Gateway-session transport tests and shared test doubles."""

from itertools import repeat
import time
import unittest
from unittest.mock import Mock, patch

from fl_curiosity.gateway import GatewayError
from fl_curiosity.transport import HTTPFailure, HubLeaseUnavailable, HubMaintenance, HubTransport

URL = "https://www.upwork.com/jobs/~01"
ADDRESS = "8.8.8.8"


class Hub:
    def __init__(self):
        self.acquired, self.released = [], []
        self.route = {
            "lease_id": "managed-test",
            "provider": "fixture-provider",
            "local_proxy_url": "http://managed-test:test-password@127.0.0.1:1234",
            "external_proxy_url": "http://managed-test:test-password@proxy.test:7777",
            "expires_at": time.time() + 900,
            "session_report": {"exit_ip": ADDRESS, "session_id": "managed-test", "issued": True},
        }

    def acquire(self, **options):
        self.acquired.append(options)
        self.route["allowed_domains"] = list(options["allowed_domains"])
        return self.route

    def release(self, lease_id):
        self.released.append(lease_id)

    def call(self, method, path):
        if (method, path) != ("GET", "/v1/leases/" + self.route["lease_id"]):
            raise AssertionError("Unexpected fixture Hub operation")
        return self.route


class Response:
    status_code = 200
    headers = {}

    def __init__(self, body, status_code=200, headers=None):
        self.body = body
        self.status_code = status_code
        self.headers = headers or {}
        self.text = body.decode("utf-8", "replace")

    def iter_content(self, **options):
        yield self.body

    def close(self):
        pass


class Cookies(dict):
    def set(self, name, value, **options):
        self[name] = value


class HTTP:
    def __init__(self, route, addresses=None):
        self.trust_env = False
        self.proxies = dict.fromkeys(("http", "https"), route["local_proxy_url"])
        self.headers = {"User-Agent": "Client Agent"}
        self.cookies = Cookies()
        self.addresses = addresses if callable(addresses) else iter(addresses or repeat(ADDRESS))
        self.calls = []
        self.targets = 0
        self.closed = 0

    def get(self, url, **options):
        if self.closed:
            raise AssertionError("HTTP was closed before target acceptance")
        self.calls.append(url)
        self.targets += 1
        return Response(b"<title>Challenge - Upwork</title>" if self.targets == 1 else b"data")

    def close(self):
        self.closed += 1


class Solver:
    domains = ("www.upwork.com",)
    proxy_domains = ("challenges.cloudflare.com",)
    timeout = 20
    terminal_errors = frozenset({"ERROR_NO_SLOT_AVAILABLE"})

    def __init__(self, error=None):
        self.calls = []
        self.error = error


class ManagedTransportTests(unittest.TestCase):
    def _session(self, sid="sess-managed"):
        return {
            "session_id": sid,
            "site": "upwork",
            "route": "fixture-provider",
            "exit_ip": ADDRESS,
            "expires_at": time.time() + 900,
            "proxy_url": f"http://{sid}:test-password@127.0.0.1:1234",
            "cookies": [{"name": "cf_clearance", "value": "test", "domain": ".upwork.com"}],
            "user_agent": "Managed Agent",
            "solved_at_issue": False,
        }

    def test_clean_gateway_response_never_replaces_or_resolves(self):
        gateway = Mock()
        gateway.create_session.return_value = self._session("s1")
        gateway.check_session.return_value = {"action": "continue", "reason": "clean"}
        http = HTTP({"local_proxy_url": "http://s1:pw@127.0.0.1:1234"})
        http.targets = 1
        with (
            patch("fl_curiosity.transport.requests.Session", return_value=http),
            HubTransport(
                Solver.domains, gateway=gateway, use_session=True, solve_challenges=True
            ) as transport,
        ):
            self.assertEqual((b"data", 200, URL), transport.get(URL))
            self.assertEqual(0, transport.solves)
        gateway.close_session.assert_called_once_with("s1")

    def test_gateway_solve_updates_cookies_and_retries_on_same_session(self):
        gateway = Mock()
        gateway.create_session.return_value = self._session("s1")
        gateway.check_session.side_effect = [
            {
                "action": "continue",
                "reason": "solved",
                "cookies": [{"name": "cf_clearance", "value": "new", "domain": ".upwork.com"}],
                "user_agent": "Solved Agent",
            },
            {"action": "continue", "reason": "clean"},
        ]
        http = HTTP({"local_proxy_url": "http://s1:pw@127.0.0.1:1234"})
        with (
            patch("fl_curiosity.transport.requests.Session", return_value=http),
            HubTransport(
                Solver.domains, gateway=gateway, use_session=True, solve_challenges=True
            ) as transport,
        ):
            self.assertEqual((b"data", 200, URL), transport.get(URL))
            self.assertEqual(1, transport.solves)
            self.assertTrue(transport.solved)
            self.assertEqual("Solved Agent", http.headers["User-Agent"])
            self.assertEqual("new", http.cookies["cf_clearance"])
        gateway.close_session.assert_called_once_with("s1")

    def test_gateway_non_retryable_close_raises_permanent_blocked_failure(self):
        gateway = Mock()
        gateway.create_session.return_value = self._session("s1")
        gateway.check_session.return_value = {
            "action": "closed",
            "reason": "blocked",
            "error": "unknown_site",
            "retryable": False,
        }
        http = HTTP({"local_proxy_url": "http://s1:pw@127.0.0.1:1234"})
        with (
            patch("fl_curiosity.transport.requests.Session", return_value=http),
            HubTransport(
                Solver.domains, gateway=gateway, use_session=True, solve_challenges=True
            ) as transport,
        ):
            with self.assertRaises(HTTPFailure) as caught:
                transport.get(URL)
            self.assertTrue(caught.exception.blocked)
            self.assertTrue(caught.exception.permanent)
            self.assertIsNone(transport.route)

    def test_gateway_404_check_reopens_fresh_session(self):
        gateway = Mock()
        gateway.create_session.side_effect = [self._session("s1"), self._session("s2")]
        gateway.check_session.side_effect = [
            GatewayError(404, "unknown_session", retryable=False),
            {"action": "continue", "reason": "clean"},
        ]
        http1 = HTTP({"local_proxy_url": "http://s1:pw@127.0.0.1:1234"})
        http2 = HTTP({"local_proxy_url": "http://s2:pw@127.0.0.1:1234"})
        http2.targets = 1
        with (
            patch("fl_curiosity.transport.requests.Session", side_effect=[http1, http2]),
            HubTransport(
                Solver.domains, gateway=gateway, use_session=True, solve_challenges=True
            ) as transport,
        ):
            self.assertEqual((b"data", 200, URL), transport.get(URL))
            self.assertEqual("s2", transport.route["lease_id"])
        gateway.close_session.assert_called_once_with("s2")

    def test_gateway_retryable_close_raises_lease_unavailable(self):
        gateway = Mock()
        gateway.create_session.return_value = self._session("s1")
        gateway.check_session.return_value = {
            "action": "closed",
            "reason": "blocked",
            "error": "no_healthy_provider",
            "retryable": True,
        }
        http = HTTP({"local_proxy_url": "http://s1:pw@127.0.0.1:1234"})
        with (
            patch("fl_curiosity.transport.requests.Session", return_value=http),
            HubTransport(
                Solver.domains, gateway=gateway, use_session=True, solve_challenges=True
            ) as transport,
        ):
            with self.assertRaises(HubLeaseUnavailable):
                transport.get(URL)
        self.assertIsInstance(HubLeaseUnavailable(), HubMaintenance)


if __name__ == "__main__":
    unittest.main()
