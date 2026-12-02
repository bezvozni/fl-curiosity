"""Borrow the existing HTTP/lease for managed solving and observe submissions."""

import time
from itertools import repeat
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from session_provider import ResourceSession, VPNHubClient
from session_provider import SolverError, SolverUnsettled

from .transport import HTTPFailure, HubTransport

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
            raise AssertionError("Borrowed HTTP was closed before target acceptance")
        self.calls.append(url)
        if url == "https://api.ipify.org/":
            address = self.addresses() if callable(self.addresses) else next(self.addresses)
            return Response(address.encode())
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
    def test_solver_permission_prepares_route_but_clean_target_never_loads_solver(self):
        hub = Hub()
        http = HTTP(hub.route)
        http.targets = 1
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            patch("session_provider.create_solver") as factory,
            HubTransport(Solver.domains, hub=hub, solve_challenges=True) as transport,
        ):
            self.assertEqual((b"data", 200, URL), transport.get(URL))
            self.assertTrue(transport.solve_challenges)
            self.assertTrue(hub.acquired[0]["external"])
            self.assertIn("api.ipify.org", hub.acquired[0]["allowed_domains"])
            self.assertEqual(0, transport.solves)
            self.assertFalse(transport.solved)
            factory.assert_not_called()

    def test_enabled_challenge_loads_common_solver_once_and_returns_verified_capture(self):
        hub, solver = Hub(), Solver()
        http = HTTP(hub.route)
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            patch("session_provider.create_solver", return_value=solver) as factory,
            HubTransport(Solver.domains, hub=hub, solve_challenges=True) as transport,
        ):
            self.assertEqual((b"data", 200, URL), transport.get(URL))
            factory.assert_called_once_with(URL, allowed_domains=Solver.domains)
            self.assertEqual(1, transport.solves)
            self.assertTrue(transport.solved)
        self.assertEqual(2, http.calls.count(URL))
        self.assertEqual(1, len(solver.calls))

    def test_post_solution_404_keeps_its_response_instead_of_initial_challenge(self):
        hub, solver = Hub(), Solver()

        class MissingHTTP(HTTP):
            def get(self, url, **options):
                response = super().get(url, **options)
                if url == URL and self.targets > 1:
                    response = Response(b"removed gig")
                    response.status_code = 404
                return response

        http = MissingHTTP(hub.route)
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
        ):
            with self.assertRaisesRegex(HTTPFailure, "^HTTP 404$") as caught:
                transport.get(URL)
            self.assertEqual(b"removed gig", caught.exception.body)
            self.assertEqual(404, caught.exception.status_code)
            self.assertFalse(caught.exception.blocked)
            self.assertEqual(1, transport.solves)
        self.assertEqual(2, http.calls.count(URL))

    def test_post_solution_byte_limit_does_not_replace_failure_with_initial_body(self):
        hub, solver = Hub(), Solver()

        class LargeHTTP(HTTP):
            def get(self, url, **options):
                response = super().get(url, **options)
                return Response(b"x" * 49) if url == URL and self.targets > 1 else response

        http = LargeHTTP(hub.route)
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            HubTransport(Solver.domains, hub=hub, solver=solver, max_body_bytes=48) as transport,
        ):
            with self.assertRaisesRegex(HTTPFailure, "^Response exceeds byte limit$") as caught:
                transport.get(URL)
            self.assertIsNone(caught.exception.body)
            self.assertEqual(0, caught.exception.status_code)
            self.assertEqual(1, transport.solves)
        self.assertEqual(2, http.calls.count(URL))

    def test_read_only_post_solution_network_failure_is_sanitized_and_retryable(self):
        from curl_cffi import requests

        hub, solver = Hub(), Solver()

        class BrokenHTTP(HTTP):
            def get(self, url, **options):
                response = super().get(url, **options)
                if url == URL and self.targets > 1:
                    raise requests.exceptions.ConnectionError("http://private:secret@example.test")
                return response

        http = BrokenHTTP(hub.route)
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
        ):
            with self.assertRaisesRegex(HTTPFailure, "^Solver route network failure$") as caught:
                transport.get(URL)
            self.assertFalse(caught.exception.blocked)
            self.assertEqual(1, transport.solves)
            self.assertTrue(transport.solved)
        self.assertEqual(1, len(solver.calls))

    def test_post_native_ready_ip_probe_failure_does_not_replay_payment(self):
        from curl_cffi import requests

        hub, solver = Hub(), Solver()

        class BrokenIPHTTP(HTTP):
            def get(self, url, **options):
                if url == "https://api.ipify.org/" and solver.calls:
                    raise requests.exceptions.ConnectionError("http://private:secret@example.test")
                return super().get(url, **options)

        http = BrokenIPHTTP(hub.route)
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
        ):
            with self.assertRaisesRegex(HTTPFailure, "^Solver route network failure$") as caught:
                transport.get(URL)
            self.assertFalse(caught.exception.blocked)
            self.assertEqual(1, transport.solves)
            self.assertTrue(transport.solved)
        self.assertEqual(1, len(solver.calls))

    def test_read_only_hub_probe_network_failures_before_submission_are_retryable(self):
        from urllib.error import HTTPError, URLError

        for error in (
            TimeoutError("private detail"),
            URLError("private detail"),
            HTTPError("http://hub.invalid", 503, "service unavailable", {}, None),
        ):
            with self.subTest(error=type(error).__name__):
                hub, solver = Hub(), Solver()
                http = HTTP(hub.route)
                with (
                    patch("fl_parsing.transport.requests.Session", return_value=http),
                    patch.object(hub, "call", side_effect=error),
                    HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
                ):
                    with self.assertRaisesRegex(
                        HTTPFailure, "^Solver route network failure$"
                    ) as caught:
                        transport.get(URL)
                    self.assertFalse(caught.exception.blocked)
                    self.assertEqual(0, transport.solves)
                    self.assertFalse(transport.solved)
                self.assertEqual(1, len(hub.acquired))
                self.assertFalse(solver.calls)

    def test_read_only_hub_probe_timeout_after_native_ready_does_not_replay_payment(self):
        hub, solver = Hub(), Solver()
        http = HTTP(hub.route)
        call = hub.call

        def live(*args):
            if solver.calls and http.targets >= 2:
                raise TimeoutError("private detail")
            return call(*args)

        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            patch.object(hub, "call", side_effect=live),
            HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
        ):
            with self.assertRaisesRegex(HTTPFailure, "^Solver route network failure$") as caught:
                transport.get(URL)
            self.assertFalse(caught.exception.blocked)
            self.assertEqual(1, transport.solves)
            self.assertTrue(transport.solved)
        self.assertEqual(1, len(hub.acquired))
        self.assertEqual(1, len(solver.calls))

    def test_unknown_network_failure_inside_submission_stays_terminal(self):
        from urllib.error import HTTPError, URLError

        for error in (
            TimeoutError("private detail"),
            URLError("private detail"),
            HTTPError("http://vendor.invalid", 503, "service unavailable", {}, None),
        ):
            with self.subTest(error=type(error).__name__):
                hub, solver = Hub(), Solver(error)
                http = HTTP(hub.route)
                with (
                    patch("fl_parsing.transport.requests.Session", return_value=http),
                    HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
                ):
                    with self.assertRaises(HTTPFailure) as caught:
                        transport.get(URL)
                    self.assertEqual(
                        "Solver failed: " + type(error).__name__, str(caught.exception)
                    )
                    self.assertTrue(caught.exception.blocked)
                    self.assertEqual(1, transport.solves)
                    self.assertTrue(transport.solved)
                self.assertEqual(1, len(solver.calls))

    def test_post_solution_hard_block_keeps_actual_body_status_and_one_payment(self):
        blocked_pages = (
            (
                403,
                b'<title>Attention Required! | Cloudflare</title><div id="cf-error-details">'
                b"You have been blocked</div>",
                "HTTP 403",
            ),
            (200, b"<title>Access Denied</title><p>Access denied</p>", "Target access denied"),
        )
        for status, body, message in blocked_pages:
            with self.subTest(status=status):
                hub, solver = Hub(), Solver()

                class BlockedHTTP(HTTP):
                    def get(self, url, **options):
                        response = super().get(url, **options)
                        if url == URL and self.targets > 1:
                            response = Response(body)
                            response.status_code = status
                        return response

                http = BlockedHTTP(hub.route)
                with (
                    patch("fl_parsing.transport.requests.Session", return_value=http),
                    HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
                ):
                    with self.assertRaises(HTTPFailure) as caught:
                        transport.get(URL)
                    self.assertEqual(message, str(caught.exception))
                    self.assertEqual(body, caught.exception.body)
                    self.assertEqual(status, caught.exception.status_code)
                    self.assertTrue(caught.exception.blocked)
                    self.assertEqual(1, transport.solves)
                self.assertEqual(1, len(solver.calls))
                self.assertEqual(2, http.calls.count(URL))

    def test_solution_monotonic_budget_survives_wall_rollback_before_target_read(self):
        wall, monotonic = [1000.0], [100.0]
        hub, solver = Hub(), Solver()
        hub.route["expires_at"] = wall[0] + 900
        post_solution_ips = []
        target_timeouts = []

        class RollbackHTTP(HTTP):
            def get(self, url, **options):
                response = super().get(url, **options)
                if url == "https://api.ipify.org/" and solver.calls:
                    post_solution_ips.append(url)
                    if len(post_solution_ips) == 2:
                        wall[0] -= 500
                if url == URL and self.targets > 1:
                    target_timeouts.append(options["timeout"])

                    class SlowResponse(Response):
                        def iter_content(self, **options):
                            monotonic[0] += 11
                            yield self.body

                    return SlowResponse(b"late data")
                return response

        solve = solver.solve

        def short_solution(*args):
            result = solve(*args)
            result["expires_in"] = 20
            return result

        http = RollbackHTTP(hub.route)
        clock = SimpleNamespace(time=lambda: wall[0], monotonic=lambda: monotonic[0])
        with (
            patch("fl_parsing.transport.time", clock),
            patch("fl_parsing.transport.requests.Session", return_value=http),
            patch.object(solver, "solve", side_effect=short_solution),
            HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
        ):
            with self.assertRaisesRegex(HTTPFailure, "^Response exceeded total time limit$"):
                transport.get(URL)
            self.assertEqual(1, transport.solves)
        self.assertEqual([10.0], target_timeouts)
        self.assertEqual(1, len(solver.calls))

    def test_managed_borrow_keeps_one_lease_http_cookies_and_target_acceptance(self):
        hub, solver, borrowed = Hub(), Solver(), []
        http = HTTP(hub.route)

        class ObservedSession(ResourceSession):
            def __init__(self, *args, **options):
                super().__init__(*args, **options)
                borrowed.append(self)

            def open(self):
                result = super().open()
                self.observed_context = self.context
                return result

        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            patch("session_provider.ResourceSession", ObservedSession),
            HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
        ):
            body, status, effective = transport.get(URL)
            self.assertEqual((b"data", 200, URL), (body, status, effective))
            self.assertEqual(1, len(borrowed))
            self.assertIs(borrowed[0].route, hub.route)
            self.assertIs(borrowed[0].observed_context, http)
            self.assertFalse(borrowed[0].status["ready"])
            self.assertEqual(0, http.closed)
            self.assertFalse(hub.released)
            self.assertEqual(1, transport.solves)
            self.assertLessEqual(transport.deadline, time.monotonic() + 110)
        self.assertEqual(1, len(hub.acquired))
        self.assertEqual(["managed-test"], hub.released)
        self.assertEqual(1, http.closed)
        self.assertEqual([(URL, hub.route["external_proxy_url"])], solver.calls)
        self.assertGreaterEqual(http.calls.count("https://api.ipify.org/"), 2)
        self.assertEqual(2, http.calls.count(URL))
        self.assertEqual("Managed Agent", http.headers["User-Agent"])
        self.assertEqual("test", http.cookies["cf_clearance"])

    def test_bad_binding_or_pre_submit_ip_does_not_submit(self):
        for failure in ("external_credentials", "http_binding", "observed_ip"):
            with self.subTest(failure=failure):
                hub, solver = Hub(), Solver()
                http = HTTP(
                    hub.route,
                    addresses=("8.8.4.4",) if failure == "observed_ip" else None,
                )
                if failure == "external_credentials":
                    hub.route["external_proxy_url"] = "http://other:test-password@proxy.test:7777"
                if failure == "http_binding":
                    http.proxies["https"] = "http://other:password@127.0.0.1:1234"
                with (
                    patch("fl_parsing.transport.requests.Session", return_value=http),
                    HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
                ):
                    with self.assertRaises(HTTPFailure):
                        transport.get(URL)
                    self.assertEqual(0, transport.solves)
                    self.assertFalse(transport.solved)
                    self.assertEqual(0, http.closed)
                    self.assertFalse(hub.released)
                self.assertFalse(solver.calls)
                self.assertEqual(["managed-test"], hub.released)

    def test_after_paid_ip_change_is_terminal_and_not_a_second_submission(self):
        hub, solver = Hub(), Solver()
        http = HTTP(hub.route, addresses=lambda: "8.8.4.4" if solver.calls else ADDRESS)
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
        ):
            with self.assertRaisesRegex(HTTPFailure, "Solver route IP changed"):
                transport.get(URL)
            self.assertEqual(1, transport.solves)
            self.assertTrue(transport.solved)
            self.assertEqual(1, http.calls.count(URL))
            self.assertEqual(0, http.closed)
        self.assertEqual(1, len(solver.calls))
        self.assertEqual(["managed-test"], hub.released)

    def test_challenge_without_enabled_solver_never_submits(self):
        hub, solver = Hub(), Solver()
        http = HTTP(hub.route)
        with (
            patch("fl_parsing.transport.requests.Session", return_value=http),
            HubTransport(Solver.domains, hub=hub) as transport,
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
            HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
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

    def test_short_parser_deadline_rejects_before_ip_probe_and_payment(self):
        hub, solver = Hub(), Solver()
        transport = HubTransport(Solver.domains, hub=hub, solver=solver)
        transport.route = hub.route
        transport.http = HTTP(hub.route)
        transport.deadline = time.monotonic() + solver.timeout + 79
        transport._challenge_response = (b"<title>Challenge - Upwork</title>", 403, URL, {})
        with self.assertRaisesRegex(HTTPFailure, "^Not enough lease lifetime for solver$"):
            transport._solve(URL)
        self.assertEqual(0, transport.solves)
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

    def test_exhausted_release_timeout_drops_route_without_failing_close(self):
        hub = Hub()
        transport = HubTransport(Solver.domains, hub=hub)
        transport.route = hub.route
        transport.deadline = time.monotonic() + 900
        unconfirmed = []
        transport._release_unconfirmed = unconfirmed.append
        with (
            patch.object(hub, "release", side_effect=TimeoutError()) as release,
            patch("fl_parsing.transport.time.sleep"),
        ):
            transport.close()
            self.assertEqual(release.call_count, 3)
        # The lease expires by its TTL; acquisition is never replayed here.
        self.assertIsNone(transport.route)
        self.assertEqual([hub.route], unconfirmed)
        self.assertFalse(hub.acquired)

    def test_unconfirmed_release_next_request_uses_new_lease_and_new_http(self):
        hub = Hub()
        old_http = HTTP(hub.route)
        old_http.cookies.set("old", "cookie")
        transport = HubTransport(Solver.domains, hub=hub)
        transport.route, transport.http = hub.route, old_http
        transport.deadline = time.monotonic() + 900
        with (
            patch.object(hub, "release", side_effect=TimeoutError()),
            patch("fl_parsing.transport.time.sleep"),
        ):
            transport.close()
        self.assertEqual(1, old_http.closed)
        new_http = HTTP(hub.route)
        with patch("fl_parsing.transport.requests.Session", return_value=new_http) as session:
            transport._open()
        self.assertEqual(1, len(hub.acquired))
        self.assertEqual(1, session.call_count)
        self.assertIs(new_http, transport.http)
        self.assertIsNot(old_http, transport.http)
        transport.close()

    def test_unconfirmed_release_never_replaces_the_original_exception(self):
        hub = Hub()
        transport = HubTransport(Solver.domains, hub=hub)
        transport.route, transport.http = hub.route, HTTP(hub.route)
        with (
            patch.object(hub, "release", side_effect=TimeoutError()),
            patch("fl_parsing.transport.time.sleep"),
        ):
            with self.assertRaisesRegex(HTTPFailure, "^fixture_request$"):
                with transport:
                    raise HTTPFailure("fixture_request")
            self.assertIsNone(transport.route)
            # A failure of the HTTP close itself still propagates after release.
            transport.route, transport.http = hub.route, HTTP(hub.route)
            transport.http.close = lambda: (_ for _ in ()).throw(RuntimeError("fixture_http"))
            with self.assertRaisesRegex(RuntimeError, "fixture_http"):
                transport.close()
        self.assertIsNone(transport.route)
        self.assertIsNone(transport.http)

    def test_other_release_errors_keep_identity_for_explicit_retry(self):
        hub = Hub()
        transport = HubTransport(Solver.domains, hub=hub)
        transport.route = hub.route
        with patch.object(hub, "release", side_effect=RuntimeError("fixture_release")):
            with self.assertRaisesRegex(RuntimeError, "fixture_release"):
                transport.close()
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


class BinaryMediaProtectionTests(unittest.TestCase):
    def test_binary_media_body_is_not_parsed_as_html(self):
        body = b"\x00\x00\x00\x18ftypmp42<![\x10\xff\x07garbage"
        with patch("session_provider.classify_challenge") as classify:
            for status in (200, 206):
                self.assertIsNone(
                    HubTransport._protection(
                        body, {"content-type": "video/mp4;codecs=avc1"}, status=status
                    )
                )
            classify.assert_not_called()
            classify.return_value = "challenge"
            self.assertTrue(HubTransport._challenge(b"<html>", {"Content-Type": "text/html"}))
            self.assertEqual(
                HubTransport._protection(body, {"Content-Type": "video/mp4"}, status=403),
                "challenge",
            )
            self.assertEqual(classify.call_count, 2)


if __name__ == "__main__":
    unittest.main()
