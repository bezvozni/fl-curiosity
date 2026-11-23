"""Borrow the existing HTTP/lease for managed solving, keeping parser budgets."""

import time
import unittest
from unittest.mock import patch

from antibot_bypass import ManagedSession, VPNHubClient
from antibot_bypass import SolverError, SolverUnsettled

from .transport import HTTPFailure, HubTransport, SolveBudget

URL = "https://www.upwork.com/jobs/~01"
ADDRESS = "203.0.113.1"


class Hub:
    def __init__(self):
        self.acquired, self.released = [], []
        self.route = {
            "lease_id": "managed-test",
            "local_proxy_url": "http://managed-test:test-password@127.0.0.1:1234",
            "external_proxy_url": "http://managed-test:test-password@proxy.test:7777",
            "expires_at": time.time() + 900,
            "session_report": {"exit_ip": ADDRESS},
        }

    def acquire(self, **options):
        self.acquired.append(options)
        self.route["allowed_domains"] = list(options["allowed_domains"])
        return self.route

    def release(self, lease_id):
        self.released.append(lease_id)


class Response:
    status_code = 200
    headers = {}

    def __init__(self, body):
        self.body = body
        self.text = body.decode()

    def iter_content(self, **options):
        yield self.body

    def close(self):
        pass


class Cookies(dict):
    def set(self, name, value, **options):
        self[name] = value


class HTTP:
    def __init__(self, route, addresses=(ADDRESS, ADDRESS)):
        self.trust_env = False
        self.proxies = dict.fromkeys(("http", "https"), route["local_proxy_url"])
        self.headers = {"User-Agent": "Client Agent"}
        self.cookies = Cookies()
        self.addresses = iter(addresses)
        self.calls = []
        self.targets = 0
        self.closed = 0

    def get(self, url, **options):
        if self.closed:
            raise AssertionError("Borrowed HTTP was closed before target acceptance")
        self.calls.append(url)
        if url == "https://api.ipify.org/":
            return Response(next(self.addresses).encode())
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

    def solve(self, url, proxy):
        self.calls.append((url, proxy))
        if self.error is not None:
            raise self.error
        return {
            "user_agent": "Managed Agent",
            "cookies": {"cf_clearance": "test"},
            "expires_in": 120,
        }


class ManagedTransportTests(unittest.TestCase):
    def test_managed_borrow_keeps_one_lease_http_cookies_and_target_acceptance(self):
        hub, solver, borrowed = Hub(), Solver(), []
        http = HTTP(hub.route)

        class ObservedSession(ManagedSession):
            def __init__(self, *args, **options):
                super().__init__(*args, **options)
                borrowed.append(self)

        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            patch("antibot_bypass.ManagedSession", ObservedSession),
            HubTransport(
                Solver.domains, hub=hub, solver=solver, solve_budget=SolveBudget(1)
            ) as transport,
        ):
            body, status, effective = transport.get(URL)
            self.assertEqual((b"data", 200, URL), (body, status, effective))
            self.assertEqual(1, len(borrowed))
            self.assertIs(borrowed[0].route, hub.route)
            self.assertIs(borrowed[0].http, http)
            self.assertFalse(borrowed[0].owns_lease)
            self.assertFalse(borrowed[0].owns_http)
            self.assertTrue(borrowed[0].closed)
            self.assertEqual(0, http.closed)
            self.assertFalse(hub.released)
            self.assertEqual(1, transport.solves)
            self.assertEqual(0, transport.solve_budget.remaining)
            self.assertLessEqual(transport.deadline, time.monotonic() + 110)
        self.assertEqual(1, len(hub.acquired))
        self.assertEqual(["managed-test"], hub.released)
        self.assertEqual(1, http.closed)
        self.assertEqual([(URL, hub.route["external_proxy_url"])], solver.calls)
        self.assertEqual(2, http.calls.count("https://api.ipify.org/"))
        self.assertEqual(2, http.calls.count(URL))
        self.assertEqual("Managed Agent", http.headers["User-Agent"])
        self.assertEqual("test", http.cookies["cf_clearance"])

    def test_bad_binding_or_pre_submit_ip_does_not_spend_budget(self):
        for failure in ("external_credentials", "http_binding", "observed_ip"):
            with self.subTest(failure=failure):
                hub, solver, budget = Hub(), Solver(), SolveBudget(1)
                http = HTTP(
                    hub.route,
                    addresses=("203.0.113.2",) if failure == "observed_ip" else (ADDRESS, ADDRESS),
                )
                if failure == "external_credentials":
                    hub.route["external_proxy_url"] = "http://other:test-password@proxy.test:7777"
                if failure == "http_binding":
                    http.proxies["https"] = "http://other:password@127.0.0.1:1234"
                with (
                    patch("fl_parsing.transport.requests.Session", return_value=http),
                    HubTransport(
                        Solver.domains, hub=hub, solver=solver, solve_budget=budget
                    ) as transport,
                ):
                    with self.assertRaises(HTTPFailure):
                        transport.get(URL)
                    self.assertEqual(0, transport.solves)
                    self.assertFalse(transport.solved)
                    self.assertEqual(1, budget.remaining)
                    self.assertEqual(0, http.closed)
                    self.assertFalse(hub.released)
                self.assertFalse(solver.calls)
                self.assertEqual(["managed-test"], hub.released)

    def test_after_paid_ip_change_is_terminal_and_not_a_second_submission(self):
        hub, solver = Hub(), Solver()
        http = HTTP(hub.route, addresses=(ADDRESS, "203.0.113.2"))
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            HubTransport(
                Solver.domains, hub=hub, solver=solver, solve_budget=SolveBudget(1)
            ) as transport,
        ):
            with self.assertRaisesRegex(HTTPFailure, "Solver route IP changed"):
                transport.get(URL)
            self.assertEqual(1, transport.solves)
            self.assertTrue(transport.solved)
            self.assertEqual(0, transport.solve_budget.remaining)
            self.assertEqual(1, http.calls.count(URL))
            self.assertEqual(0, http.closed)
        self.assertEqual(1, len(solver.calls))
        self.assertEqual(["managed-test"], hub.released)

    def test_exhausted_budget_keeps_previous_failure_contract(self):
        hub, solver = Hub(), Solver()
        http = HTTP(hub.route)
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            HubTransport(
                Solver.domains, hub=hub, solver=solver, solve_budget=SolveBudget(0)
            ) as transport,
        ):
            with self.assertRaisesRegex(HTTPFailure, "^Browser challenge$"):
                transport.get(URL)
            self.assertEqual(0, transport.solves)
            self.assertFalse(transport.solved)
        self.assertFalse(solver.calls)
        self.assertEqual(1, http.calls.count(URL))

    def test_known_provider_error_is_sanitized_without_replay(self):
        hub = Hub()
        solver = Solver(
            SolverError(
                "http://private:secret@example.test", provider_error="ERROR_NO_SLOT_AVAILABLE"
            )
        )
        http = HTTP(hub.route)
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
        ):
            with self.assertRaisesRegex(
                HTTPFailure, "^Solver failed: SolverError: ERROR_NO_SLOT_AVAILABLE$"
            ):
                transport.get(URL)
        self.assertEqual(1, len(solver.calls))
        self.assertEqual(1, http.calls.count(URL))

    def test_solver_ready_does_not_accept_a_still_blocked_target(self):
        hub, solver = Hub(), Solver()

        class BlockedHTTP(HTTP):
            def get(self, url, **options):
                response = super().get(url, **options)
                return (
                    response
                    if "ipify.org" in url
                    else Response(b"<title>Challenge - Upwork</title>")
                )

        http = BlockedHTTP(hub.route)
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            HubTransport(
                Solver.domains, hub=hub, solver=solver, solve_budget=SolveBudget(1)
            ) as transport,
        ):
            with self.assertRaisesRegex(HTTPFailure, "^Browser challenge$"):
                transport.get(URL)
            self.assertEqual(1, transport.solves)
            self.assertEqual(2, http.calls.count(URL))
        self.assertEqual(1, len(solver.calls))
        self.assertEqual(["managed-test"], hub.released)

    def test_solver_httpfailure_cannot_expose_private_exception_text(self):
        hub = Hub()
        solver = Solver(HTTPFailure("http://private:secret@example.test"))
        http = HTTP(hub.route)
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
        ):
            with self.assertRaisesRegex(HTTPFailure, "^Solver failed: HTTPFailure$"):
                transport.get(URL)
        self.assertEqual(1, len(solver.calls))

    def test_short_parser_deadline_rejects_before_ip_probe_payment_and_budget(self):
        hub, solver, budget = Hub(), Solver(), SolveBudget(1)
        transport = HubTransport(Solver.domains, hub=hub, solver=solver, solve_budget=budget)
        transport.route = hub.route
        transport.http = HTTP(hub.route)
        transport.deadline = time.monotonic() + solver.timeout + 79
        with self.assertRaisesRegex(HTTPFailure, "^Not enough lease lifetime for solver$"):
            transport._solve(URL)
        self.assertEqual(1, budget.remaining)
        self.assertFalse(solver.calls)
        self.assertFalse(transport.http.calls)
        self.assertFalse(hub.acquired)
        self.assertFalse(hub.released)

    def test_only_native_completed_impulse_failure_gets_a_safe_discriminator(self):
        for error, expected in (
            (
                SolverError("impulse_task_terminal_failure"),
                "Solver failed: SolverError: impulse_task_terminal_failure",
            ),
            (SolverError("solver_submission_rejected"), "Solver failed: SolverError"),
            (SolverUnsettled("impulse_task_terminal_failure"), "Solver failed: SolverUnsettled"),
            (SolverError("http://private:secret@example.test"), "Solver failed: SolverError"),
        ):
            with self.subTest(error=type(error).__name__, expected=expected):
                hub = Hub()
                solver = Solver(error)
                http = HTTP(hub.route)
                with (
                    patch("fl_parsing.transport.requests.Session", return_value=http),
                    HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
                ):
                    with self.assertRaises(HTTPFailure) as captured:
                        transport.get(URL)
                    self.assertEqual(str(captured.exception), expected)
                self.assertEqual(len(solver.calls), 1)
                self.assertEqual(hub.released, ["managed-test"])

    def test_close_retries_only_release_of_the_same_lease_after_timeout(self):
        hub = Hub()
        http = HTTP(hub.route)
        transport = HubTransport(Solver.domains, hub=hub)
        transport.route, transport.http = hub.route, http
        with (
            patch.object(
                hub, "release", side_effect=[TimeoutError(), {"released": True}]
            ) as release,
            patch("fl_parsing.transport.time.sleep"),
        ):
            transport.close()
        self.assertEqual(release.call_count, 2)
        self.assertEqual([call.args for call in release.call_args_list], [("managed-test",)] * 2)
        self.assertEqual(http.closed, 1)
        self.assertIsNone(transport.route)
        self.assertFalse(hub.acquired)

    def test_exhausted_release_keeps_identity_for_explicit_retry(self):
        hub = Hub()
        transport = HubTransport(Solver.domains, hub=hub)
        transport.route = hub.route
        transport.deadline = time.monotonic() + 900
        with (
            patch.object(hub, "release", side_effect=TimeoutError()) as release,
            patch("fl_parsing.transport.time.sleep"),
        ):
            with self.assertRaises(TimeoutError):
                transport.close()
            self.assertEqual(release.call_count, 3)
            with self.assertRaises(TimeoutError):
                transport._open()
            self.assertEqual(release.call_count, 6)
            self.assertFalse(hub.acquired)
        self.assertIs(transport.route, hub.route)
        transport.close()
        self.assertIsNone(transport.route)
        self.assertEqual(hub.released, ["managed-test"])

    def test_lost_release_reply_then_native_404_finishes_without_acquisition(self):
        from urllib.error import HTTPError

        hub = VPNHubClient()
        transport = HubTransport(Solver.domains, hub=hub)
        transport.route = Hub().route
        missing = HTTPError("http://127.0.0.1/v1/leases/managed-test", 404, "Not Found", {}, None)
        with (
            patch.object(hub, "call", side_effect=[TimeoutError(), missing]) as call,
            patch("fl_parsing.transport.time.sleep"),
        ):
            transport.close()
        self.assertEqual(
            [item.args for item in call.call_args_list],
            [("DELETE", "/v1/leases/managed-test")] * 2,
        )
        self.assertIsNone(transport.route)

    def test_release_programming_failure_is_not_retried_or_forgotten(self):
        hub = Hub()
        transport = HubTransport(Solver.domains, hub=hub)
        transport.route = hub.route
        with patch.object(hub, "release", side_effect=ValueError("invalid")) as release:
            with self.assertRaises(ValueError):
                transport.close()
        self.assertEqual(release.call_count, 1)
        self.assertIs(transport.route, hub.route)


if __name__ == "__main__":
    unittest.main()
