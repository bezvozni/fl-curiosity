"""CAPTCHA solving has no local lifetime quota; session safety still applies."""

from contextlib import redirect_stdout
import importlib
import inspect
import io
import unittest
from unittest.mock import patch

from .test_managed_transport import HTTP, Hub, Solver, URL
from .transport import HubTransport
from .upwork.details import collect_details
from .upwork.http import collect_run


class CaptchaPolicyTests(unittest.TestCase):
    def test_public_collection_apis_have_no_captcha_quota(self):
        for function in (HubTransport, collect_details, collect_run):
            with self.subTest(function=function.__name__):
                parameters = inspect.signature(function).parameters
                self.assertNotIn("max_solves", parameters)
                self.assertNotIn("solve_budget", parameters)

    def test_all_collector_help_removes_the_local_captcha_quota_option(self):
        for name, arguments in (
            ("fl_parsing.__main__", ["collect", "upwork", "--help"]),
            ("fl_parsing.__main__", ["monitor", "upwork", "--help"]),
            ("fl_parsing.fiverr.catalogue", ["--help"]),
            ("fl_parsing.upwork.details", ["--help"]),
            ("fl_parsing.upwork.watch", ["--help"]),
            ("fl_parsing.upwork.upwork", ["--help"]),
        ):
            with self.subTest(module=name, arguments=arguments):
                output = io.StringIO()
                with redirect_stdout(output), self.assertRaises(SystemExit) as caught:
                    importlib.import_module(name).main(arguments)
                self.assertEqual(caught.exception.code, 0)
                self.assertNotIn("--max-solves", output.getvalue())

    def test_twenty_new_lease_challenges_are_solved_without_a_lifetime_quota(self):
        class NewLeases(Hub):
            def acquire(self, **options):
                identity = "managed-test-" + str(len(self.acquired) + 1)
                self.route = {
                    **self.route,
                    "lease_id": identity,
                    "local_proxy_url": f"http://{identity}:test-password@127.0.0.1:1234",
                    "external_proxy_url": f"http://{identity}:test-password@proxy.test:7777",
                }
                return super().acquire(**options)

        hub, solver = NewLeases(), Solver()
        sessions = []

        def make_http(**options):
            session = HTTP(hub.route)
            sessions.append(session)
            return session

        with (
            patch("fl_parsing.transport.requests.Session", side_effect=make_http),
            HubTransport(Solver.domains, hub=hub, solver=solver) as transport,
        ):
            for index in range(20):
                with self.subTest(challenge=index + 1):
                    self.assertEqual(transport.get(URL), (b"data", 200, URL))
                    transport.close()
            self.assertEqual(transport.solves, 20)
        self.assertEqual(len(solver.calls), 20)
        self.assertEqual(len(hub.acquired), 20)
        self.assertEqual(len(hub.released), 20)
        self.assertEqual(len(set(hub.released)), 20)
        self.assertTrue(all(session.closed == 1 for session in sessions))


if __name__ == "__main__":
    unittest.main()
