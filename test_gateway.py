"""Tests for standalone HTTP gateway/route clients and HubTransport gateway mode."""

import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import urllib.error

from .fiverr.catalogue import Catalogue
from .gateway import (
    GatewayClient,
    GatewayError,
    RouteClient,
    extra_domains_for_site,
    relocate_proxy_url,
    site_for_domains,
)
from .transport import HTTPFailure, HubLeaseUnavailable, HubMaintenance, HubTransport


class FakeResponse:
    def __init__(self, body, status_code=200, headers=None, url="https://www.upwork.com/jobs/~01"):
        self._body = body
        self.status_code = status_code
        self.headers = headers or {}
        self.url = url

    def iter_content(self, chunk_size=65536):
        yield self._body

    def close(self):
        pass


class FakeHTTP:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers = {}
        self.cookies = Mock()
        self.calls = []
        self.closed = 0

    def get(self, url, **options):
        self.calls.append((url, options))
        return self.responses.pop(0)

    def close(self):
        self.closed += 1


class GatewayHelperTests(unittest.TestCase):
    def test_site_mapping_and_extra_domains(self):
        self.assertEqual("fiverr", site_for_domains(("www.fiverr.com",)))
        self.assertEqual("upwork", site_for_domains(("www.upwork.com", "upwork.com")))
        self.assertEqual(
            "freelancehunt",
            site_for_domains(("freelancehunt.com", "content.freelancehunt.com", "youtube.com")),
        )
        self.assertIsNone(site_for_domains(("api.freelancehunt.com",)))
        self.assertIsNone(site_for_domains(("fiverr-res.cloudinary.com",)))
        self.assertEqual(
            ("youtube.com", "youtu.be"),
            extra_domains_for_site(
                "freelancehunt",
                ("freelancehunt.com", "content.freelancehunt.com", "youtube.com", "youtu.be"),
            ),
        )

    def test_docker_proxy_host_relocation(self):
        client = GatewayClient("http://127.0.0.1:18890")
        relocated = client._relocate_session(
            {"session_id": "s1", "proxy_url": "http://u:p@routes:18888"}
        )
        self.assertEqual("http://u:p@127.0.0.1:18888", relocated["proxy_url"])
        untouched = client._relocate_session(
            {"session_id": "s1", "proxy_url": "http://u:p@127.0.0.1:18888"}
        )
        self.assertEqual("http://u:p@127.0.0.1:18888", untouched["proxy_url"])
        self.assertEqual(
            "http://u:p@10.0.0.5:18888",
            relocate_proxy_url("http://u:p@127.0.0.1:18888", "10.0.0.5"),
        )


class GatewayTransportTests(unittest.TestCase):
    def _session(self, sid="sess-1", exit_ip="1.2.3.4", solved=False):
        return {
            "session_id": sid,
            "site": "upwork",
            "route": "opera-eu",
            "exit_ip": exit_ip,
            "expires_at": time.time() + 900,
            "proxy_url": f"http://{sid}:pw@127.0.0.1:18888",
            "cookies": [{"name": "cf_clearance", "value": "tok", "domain": ".upwork.com"}],
            "user_agent": "ChromeTest",
            "solved_at_issue": solved,
        }

    def test_gateway_mode_clean_page_and_close(self):
        gateway = Mock()
        gateway.create_session.return_value = self._session("s1", solved=True)
        gateway.check_session.return_value = {"action": "continue", "reason": "clean"}
        http = FakeHTTP([FakeResponse(b"<html>ok</html>", 200)])
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            HubTransport(("www.upwork.com",), gateway=gateway, solve_challenges=True) as transport,
        ):
            body, status, effective = transport.get("https://www.upwork.com/jobs/~01")
            self.assertEqual(b"<html>ok</html>", body)
            self.assertEqual(200, status)
            self.assertEqual("https://www.upwork.com/jobs/~01", effective)
            self.assertEqual(1, transport.solves)
            self.assertEqual("1.2.3.4", transport.route["session_report"]["exit_ip"])
            self.assertEqual("ChromeTest", http.headers["User-Agent"])
        gateway.close_session.assert_called_once_with("s1")

    def test_gateway_mode_solves_and_retries_same_session(self):
        gateway = Mock()
        gateway.create_session.return_value = self._session("s1", solved=False)
        gateway.check_session.side_effect = [
            {
                "action": "continue",
                "reason": "solved",
                "cookies": [{"name": "cf_clearance", "value": "fresh", "domain": ".upwork.com"}],
                "user_agent": "SolvedUA",
            },
            {"action": "continue", "reason": "clean"},
        ]
        http = FakeHTTP(
            [
                FakeResponse(b"<title>Just a moment...</title>", 403),
                FakeResponse(b"<html>job</html>", 200),
            ]
        )
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            HubTransport(("www.upwork.com",), gateway=gateway, solve_challenges=True) as transport,
        ):
            body, status, _ = transport.get("https://www.upwork.com/jobs/~01")
            self.assertEqual(b"<html>job</html>", body)
            self.assertEqual(200, status)
            self.assertEqual(1, transport.solves)
            self.assertEqual("SolvedUA", http.headers["User-Agent"])
            self.assertEqual("s1", transport.route["lease_id"])

    def test_gateway_mode_replaces_session_and_retries(self):
        gateway = Mock()
        gateway.create_session.return_value = self._session("s1", exit_ip="1.1.1.1")
        gateway.check_session.side_effect = [
            {"action": "replaced", "reason": "blocked", "session": self._session("s2", "2.2.2.2")},
            {"action": "continue", "reason": "clean"},
        ]
        http1 = FakeHTTP([FakeResponse(b"blocked", 403)])
        http2 = FakeHTTP([FakeResponse(b"ok-new-ip", 200)])
        with (
            patch("fl_parsing.transport.requests.Session", side_effect=[http1, http2]),
            HubTransport(("www.upwork.com",), gateway=gateway, solve_challenges=True) as transport,
        ):
            body, status, _ = transport.get("https://www.upwork.com/jobs/~01")
            self.assertEqual(b"ok-new-ip", body)
            self.assertEqual(200, status)
            self.assertEqual("s2", transport.route["lease_id"])
            self.assertEqual("2.2.2.2", transport.route["session_report"]["exit_ip"])
        self.assertEqual(1, http1.closed)
        self.assertEqual(1, http2.closed)
        gateway.close_session.assert_called_once_with("s2")

    def test_gateway_mode_maps_draining_and_unavailable_to_maintenance(self):
        gateway = Mock()
        gateway.create_session.side_effect = GatewayError(503, "shutting_down", retryable=True)
        with HubTransport(("www.upwork.com",), gateway=gateway, solve_challenges=True) as transport:
            with self.assertRaises(HubMaintenance):
                transport.get("https://www.upwork.com/jobs/~01")
        gateway.create_session.side_effect = GatewayError(
            503, "no_healthy_provider", retryable=True
        )
        with HubTransport(("www.upwork.com",), gateway=gateway, solve_challenges=True) as transport:
            with self.assertRaises(HubLeaseUnavailable):
                transport.get("https://www.upwork.com/jobs/~01")
        gateway.create_session.side_effect = urllib.error.URLError(ConnectionRefusedError("down"))
        with HubTransport(("www.upwork.com",), gateway=gateway, solve_challenges=True) as transport:
            with self.assertRaises(HubMaintenance):
                transport.get("https://www.upwork.com/jobs/~01")

    def test_gateway_mode_auto_selected_for_solve_challenges_on_known_sites(self):
        with HubTransport(("www.fiverr.com",), solve_challenges=True) as transport:
            self.assertIsInstance(transport.gateway, GatewayClient)
            self.assertIsNone(transport.hub)
        with HubTransport(("fiverr-res.cloudinary.com",), solve_challenges=False) as transport:
            self.assertIsNone(transport.gateway)
            self.assertIsInstance(transport.hub, RouteClient)
        with HubTransport(("api.freelancehunt.com",), solve_challenges=False) as transport:
            self.assertIsNone(transport.gateway)
            self.assertIsInstance(transport.hub, RouteClient)

    def test_fiverr_quarantined_task_pin_keeps_independent_work_admissible(self):
        root = Path(__file__).parent / "state/tests"
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            directory = Path(tmp)
            catalogue = Catalogue(directory)
            try:
                run_id = catalogue.queue.start(
                    "fiverr", "https://www.fiverr.com/seller/gig", kind="detail"
                )
                task = catalogue.queue.claim(run_id, "owner-1")
                catalogue.queue.fail(
                    task, "Hub lease acquisition outcome unknown", blocked=True, permanent=True
                )
                self.assertTrue(catalogue.global_error())
                catalogue.config["quarantined_tasks"] = [
                    {
                        "id": task["id"],
                        "run_id": run_id,
                        "status": "blocked",
                        "error": "Hub lease acquisition outcome unknown",
                        "attempts": 1,
                    }
                ]
                self.assertFalse(catalogue.global_error())
                # Mismatched pin must remain blocking.
                catalogue.config["quarantined_tasks"][0]["attempts"] = 99
                self.assertTrue(catalogue.global_error())
            finally:
                catalogue.close()


if __name__ == "__main__":
    unittest.main()
