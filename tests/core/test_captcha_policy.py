"""CAPTCHA is the gateway's job: collectors have no option, quota or counter for it."""

from contextlib import redirect_stdout
import importlib
import inspect
import io
import unittest
from unittest.mock import patch

from fl_curiosity.tests.core.test_managed_transport import HTTP, Hub, Solver, URL
from fl_curiosity.transport import HubTransport
from fl_curiosity.upwork.details import collect_details
from fl_curiosity.upwork.http import collect_run


class CaptchaPolicyTests(unittest.TestCase):
    def test_public_collection_apis_have_no_captcha_quota(self):
        for function in (HubTransport, collect_details, collect_run):
            with self.subTest(function=function.__name__):
                parameters = inspect.signature(function).parameters
                for name in ("max_solves", "solve_budget", "solver", "solve_challenges"):
                    self.assertNotIn(name, parameters)

    def test_no_collector_offers_a_captcha_option(self):
        for name, arguments in (
            ("fl_curiosity.__main__", ["collect", "upwork", "--help"]),
            ("fl_curiosity.__main__", ["monitor", "upwork", "--help"]),
            ("fl_curiosity.fiverr.collect", ["--help"]),
            ("fl_curiosity.upwork.details", ["--help"]),
            ("fl_curiosity.upwork.watch", ["--help"]),
            ("fl_curiosity.upwork.upwork", ["--help"]),
            ("fl_curiosity.freelancehunt.internals.watch", ["--help"]),
            ("fl_curiosity.freelancehunt.internals.supervise", ["--help"]),
        ):
            with self.subTest(module=name, arguments=arguments):
                output = io.StringIO()
                with redirect_stdout(output), self.assertRaises(SystemExit) as caught:
                    importlib.import_module(name).main(arguments)
                self.assertEqual(caught.exception.code, 0)
                self.assertNotIn("--max-solves", output.getvalue())
                self.assertNotIn("--solve-challenges", output.getvalue())

    def test_twenty_challenges_the_gateway_solves_reach_the_collector_as_pages(self):
        import time

        created = []
        closed = []
        checks = []

        class Gateway:
            def create_session(self, site, *, ttl_seconds=900, domains=()):
                identity = "managed-test-" + str(len(created) + 1)
                created.append(identity)
                return {
                    "session_id": identity,
                    "site": site,
                    "route": "fixture-provider",
                    "exit_ip": "8.8.8.8",
                    "expires_at": time.time() + ttl_seconds,
                    "proxy_url": f"http://{identity}:test-password@127.0.0.1:1234",
                    "cookies": [],
                    "user_agent": "Fixture",
                }

            def check_session(self, session_id, *, url, status, headers=None, body=""):
                if b"Challenge" in body:
                    checks.append(session_id)
                    return {"action": "continue", "reason": "solved", "cookies": []}
                return {"action": "continue", "reason": "clean"}

            def close_session(self, identity):
                closed.append(identity)
                return {"closed": True}

        gateway = Gateway()
        sessions = []

        def make_http(**options):
            session = HTTP({"local_proxy_url": options["proxies"]["http"]})
            sessions.append(session)
            return session

        with (
            patch("fl_curiosity.transport.requests.Session", side_effect=make_http),
            HubTransport(Solver.domains, gateway=gateway, use_session=True) as transport,
        ):
            for index in range(20):
                with self.subTest(challenge=index + 1):
                    self.assertEqual(transport.get(URL), (b"data", 200, URL))
                    transport.close()
        self.assertEqual(len(checks), 20)
        self.assertEqual(len(created), 20)
        self.assertEqual(len(closed), 20)
        self.assertEqual(len(set(closed)), 20)
        self.assertTrue(all(session.closed == 1 for session in sessions))


if __name__ == "__main__":
    unittest.main()
