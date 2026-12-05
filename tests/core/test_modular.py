"""Integration boundaries restored alongside the original platform modules."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

from fl_curiosity.tests.paths import FIVERR_FIXTURES, FREELANCEHUNT_FIXTURES, STATE_TESTS
from fl_curiosity.freelancehunt import api_resources
from fl_curiosity.model import ParseError
from fl_curiosity.freelancehunt.internals.pool import shot_pool


class ModularTests(unittest.TestCase):
    def test_known_unissued_hub_lease_rejections_defer_without_resource_or_solver(self):
        from io import BytesIO
        from urllib.error import HTTPError
        from fl_curiosity.transport import HubTransport, HubMaintenance

        for status, code in (
            (429, "pool_busy"),
            (503, "exit_probe_failed"),
            (503, "external_bridge_unavailable"),
        ):
            with self.subTest(status=status, code=code):
                hub, solver = Mock(), Mock()
                solver.domains = solver.proxy_domains = ()
                # Real solvers carry a numeric timeout; _open reserves it as lease headroom.
                solver.timeout = 240
                hub.acquire.side_effect = HTTPError(
                    "http://127.0.0.1:18889/v1/leases",
                    status,
                    "rejected",
                    {},
                    BytesIO(json.dumps({"error": code}).encode()),
                )
                with (
                    patch("fl_curiosity.transport.requests.Session") as http,
                    HubTransport(("www.upwork.com",), hub=hub, solver=solver) as transport,
                ):
                    with self.assertRaises(HubMaintenance):
                        transport.get("https://www.upwork.com/jobs/~01")
                    http.assert_not_called()
                    solver.solve.assert_not_called()
                    self.assertIsNone(transport.route)
                    self.assertEqual(transport.solves, 0)

    def test_other_hub_errors_and_ambiguous_payloads_never_become_safe_deferrals(self):
        from io import BytesIO
        from urllib.error import HTTPError
        from fl_curiosity.transport import HubTransport

        for status, payload in (
            (400, {"error": "invalid_allowed_domains"}),
            (503, {"error": "unrecognized"}),
            (503, {"error": "exit_probe_failed", "lease_id": "possibly-issued"}),
            (503, {"error": ["exit_probe_failed"]}),
        ):
            with self.subTest(status=status, payload=payload):
                raw = json.dumps(payload).encode()
                hub = Mock()
                hub.acquire.side_effect = HTTPError(
                    "http://127.0.0.1:18889/v1/leases", status, "rejected", {}, BytesIO(raw)
                )
                with HubTransport(("www.upwork.com",), hub=hub) as transport:
                    with self.assertRaises(HTTPError) as caught:
                        transport.get("https://www.upwork.com/jobs/~01")
                    self.assertEqual(caught.exception.read(), raw)
                    caught.exception.close()

    def test_gateway_check_network_error_defers_as_lease_unavailable(self):
        import time
        from fl_curiosity.tests.core.test_managed_transport import HTTP, URL
        from fl_curiosity.transport import HubLeaseUnavailable, HubTransport

        gateway = Mock()
        gateway.create_session.return_value = {
            "session_id": "managed-test",
            "site": "upwork",
            "route": "fixture-provider",
            "exit_ip": "8.8.8.8",
            "expires_at": time.time() + 900,
            "proxy_url": "http://managed-test:pw@127.0.0.1:1234",
            "cookies": [],
            "user_agent": "Fixture",
        }
        gateway.check_session.side_effect = TimeoutError("gateway read timeout")
        http = HTTP({"local_proxy_url": "http://managed-test:pw@127.0.0.1:1234"})
        with (
            patch("fl_curiosity.transport.requests.Session", return_value=http),
            HubTransport(
                ("www.upwork.com",), gateway=gateway, use_session=True, solve_challenges=True
            ) as transport,
        ):
            with self.assertRaises(HubLeaseUnavailable):
                transport.get(URL)
        gateway.close_session.assert_called_once_with("managed-test")

    def test_gateway_non_retryable_check_error_is_permanent_and_blocked(self):
        import time
        from fl_curiosity.gateway import GatewayError
        from fl_curiosity.tests.core.test_managed_transport import HTTP, URL
        from fl_curiosity.transport import HTTPFailure, HubTransport

        gateway = Mock()
        gateway.create_session.return_value = {
            "session_id": "managed-test",
            "site": "upwork",
            "route": "fixture-provider",
            "exit_ip": "8.8.8.8",
            "expires_at": time.time() + 900,
            "proxy_url": "http://managed-test:pw@127.0.0.1:1234",
            "cookies": [],
            "user_agent": "Fixture",
        }
        gateway.check_session.side_effect = GatewayError(
            400, "url_outside_session", retryable=False
        )
        http = HTTP({"local_proxy_url": "http://managed-test:pw@127.0.0.1:1234"})
        with (
            patch("fl_curiosity.transport.requests.Session", return_value=http),
            HubTransport(
                ("www.upwork.com",), gateway=gateway, use_session=True, solve_challenges=True
            ) as transport,
        ):
            with self.assertRaises(HTTPFailure) as caught:
                transport.get(URL)
            self.assertIn("url_outside_session", str(caught.exception))
            self.assertTrue(caught.exception.permanent)
            self.assertTrue(caught.exception.blocked)

    @unittest.skipUnless(os.name == "nt", "requires Windows file sharing semantics")
    def test_atomic_json_recovers_when_windows_reader_releases_destination(self):
        from fl_curiosity.artifacts import write_json

        directory = STATE_TESTS
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory) as temporary:
            target = Path(temporary) / "schedule.json"
            write_json(target, {"generation": 1})
            reader = target.open("rb")
            try:
                with patch(
                    "fl_curiosity.artifacts.time.sleep", side_effect=lambda _: reader.close()
                ):
                    write_json(target, {"generation": 2})
            finally:
                reader.close()
            self.assertEqual(json.loads(target.read_bytes()), {"generation": 2})

    def test_atomic_json_retries_only_transient_windows_replace_failures(self):
        from fl_curiosity.artifacts import write_json

        directory = STATE_TESTS
        directory.mkdir(parents=True, exist_ok=True)
        replace = Path.replace
        for code in (5, 32, 33):
            with (
                self.subTest(winerror=code),
                tempfile.TemporaryDirectory(dir=directory) as temporary,
            ):
                target = Path(temporary) / "schedule.json"
                write_json(target, {"generation": 1})
                failure = PermissionError("temporary destination sharing conflict")
                failure.winerror = code
                attempts = []

                def publish(source, destination):
                    attempts.append(source)
                    if len(attempts) == 1:
                        self.assertEqual(json.loads(target.read_bytes()), {"generation": 1})
                        raise failure
                    return replace(source, destination)

                with (
                    patch("pathlib.Path.replace", publish),
                    patch("fl_curiosity.artifacts.time.sleep"),
                ):
                    write_json(target, {"generation": 2})
                self.assertEqual(json.loads(target.read_bytes()), {"generation": 2})
                self.assertEqual(len(set(attempts)), 1)
                self.assertEqual(list(Path(temporary).iterdir()), [target])

    def test_atomic_json_persistent_or_unrelated_failure_preserves_previous_checkpoint(self):
        from fl_curiosity.artifacts import write_json

        directory = STATE_TESTS
        directory.mkdir(parents=True, exist_ok=True)
        for code in (5, 87, None):
            with (
                self.subTest(winerror=code),
                tempfile.TemporaryDirectory(dir=directory) as temporary,
            ):
                target = Path(temporary) / "schedule.json"
                write_json(target, {"generation": 1})
                failure = PermissionError("unavailable destination")
                if code is not None:
                    failure.winerror = code
                with (
                    patch("pathlib.Path.replace", side_effect=failure) as replace,
                    patch("fl_curiosity.artifacts.time.sleep") as sleep,
                    self.assertRaises(PermissionError),
                ):
                    write_json(target, {"generation": 2})
                if code == 5:
                    self.assertGreater(replace.call_count, 1)
                    self.assertLessEqual(replace.call_count, 10)
                    self.assertLessEqual(sum(call.args[0] for call in sleep.call_args_list), 1)
                else:
                    self.assertEqual(replace.call_count, 1)
                    sleep.assert_not_called()
                self.assertEqual(json.loads(target.read_bytes()), {"generation": 1})
                self.assertEqual(list(Path(temporary).iterdir()), [target])

    def test_atomic_json_temporary_file_is_not_visible_to_json_readers(self):
        from fl_curiosity.artifacts import write_json

        directory = STATE_TESTS
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory) as temporary:
            root = Path(temporary)
            target = root / "attempt.json"
            write_json(target, {"value": 1})
            replace = Path.replace

            def publish(source, destination):
                self.assertEqual(list(root.glob("*.json")), [target])
                self.assertEqual(json.loads(target.read_bytes()), {"value": 1})
                return replace(source, destination)

            with patch("pathlib.Path.replace", publish):
                write_json(target, {"value": 2})
            self.assertEqual(json.loads(target.read_bytes()), {"value": 2})

    def test_real_api_resources_retain_all_native_fields(self):
        paths = list((FREELANCEHUNT_FIXTURES / "api-samples").glob("*.json"))
        self.assertEqual(len(paths), 8)
        for path in paths:
            with self.subTest(file=path.name):
                raw = json.loads(path.read_bytes())
                records = api_resources.parse(path.read_bytes(), raw["links"]["self"]).records
                self.assertEqual(
                    [r.data for r in records],
                    raw["data"] if isinstance(raw["data"], list) else [raw["data"]],
                )

    def test_file_loader_defaults_to_hub_and_keeps_selected_route(self):
        from fl_curiosity.fiverr.internals.gig_loader import load_gig
        from fl_curiosity.fiverr.contracts import read_json, write_json

        body = (
            FIVERR_FIXTURES / "gig-audits/20261001T091125Z-video-editor/response.sanitized.html"
        ).read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory(dir=STATE_TESTS) as temp:
            root = Path(temp)
            request = root / "request.json"
            write_json(
                request,
                {
                    "item": {
                        "url": "https://www.fiverr.com/user173/do-professional-video-editing-or-whatever-you-want"
                    },
                    "config": {"hub_provider": "chosen-exit"},
                },
            )
            requester = Mock(return_value=Mock(status_code=200, text=body, headers={}))
            result = read_json(load_gig(request, root / "raw/gig.json", requester=requester))
            self.assertTrue(result["ok"])
            self.assertEqual(requester.call_args.args[1]["provider"], "hub")
            self.assertEqual(requester.call_args.args[1]["hub_provider"], "chosen-exit")

    def test_legacy_paid_provider_cannot_become_network_fallback(self):
        from fl_curiosity.fiverr.fetch.providers import request_page

        with patch(
            "fl_curiosity.fiverr.fetch.providers.get", side_effect=AssertionError("network")
        ):
            with self.assertRaisesRegex(ValueError, "legacy_provider_removed"):
                request_page("https://www.fiverr.com/", {"provider": "scraperapi"})

    def test_upwork_api_import_preserves_zero_and_unknown_native_fields(self):
        from fl_curiosity.upwork.api import import_response, connect
        from contextlib import closing

        with tempfile.TemporaryDirectory(dir=STATE_TESTS) as temp:
            root = Path(temp)
            source = root / "api.json"
            database = root / "api.sqlite"
            item = {"uid": "~001", "budget": {"fixedBudget": 0}, "extra": {"retained": True}}
            source.write_text(json.dumps([item]), encoding="utf-8")
            self.assertFalse(import_response(source, database)["network"])
            with closing(connect(database)) as db:
                budget, raw = db.execute("SELECT fixed_budget,raw_json FROM upwork_job").fetchone()
                self.assertEqual(budget, 0)
                self.assertEqual(json.loads(raw), item)

    def test_upwork_finds_installed_runtime_without_root_package_json(self):
        from fl_curiosity.upwork.upwork import run_browser

        with tempfile.TemporaryDirectory(dir=STATE_TESTS) as temp:
            home = Path(temp)
            package = (
                home / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json"
            )
            playwright = package.parent / "node_modules/playwright/package.json"
            playwright.parent.mkdir(parents=True)
            playwright.write_text("{}")

            @contextmanager
            def route(*args):
                yield home / "route.json"

            with (
                patch("fl_curiosity.upwork.upwork.Path.home", return_value=home),
                patch("fl_curiosity.upwork.upwork.shutil.which", return_value="node.exe"),
                patch("fl_curiosity.upwork.upwork.browser_route", route),
                patch("fl_curiosity.upwork.upwork.subprocess.call", return_value=0) as call,
                patch.dict("os.environ", {"PARSER_NODE_RUNTIME": ""}),
            ):
                self.assertEqual(run_browser(["node", "collect.mjs"], "auto"), 0)
                self.assertIn(str(package), call.call_args.args[0])

    def test_expired_browser_session_is_released_before_next_job(self):
        opened, closed = [], []

        @contextmanager
        def session(**options):
            number = len(opened)
            opened.append(number)

            def collect(*args, **kwargs):
                if number == 0:
                    raise RuntimeError("hub_lease_expired")
                return {"profile_id": 31}

            try:
                yield collect
            finally:
                closed.append(number)

        with (
            patch("fl_curiosity.freelancehunt.internals.pool.select_profile"),
            patch("fl_curiosity.freelancehunt.internals.pool.shot_session", side_effect=session),
        ):
            with shot_pool(profile_ids=[0]) as run:
                self.assertEqual(
                    list(run([{"kind": "employer", "target": "one"}]))[0]["message"],
                    "hub_lease_expired",
                )
                result = list(run([{"kind": "employer", "target": "two"}]))[0]
                self.assertEqual(result.get("data"), {"profile_id": 31})
        self.assertEqual(opened, [0, 1])
        self.assertEqual(closed, [0, 1])

    def test_api_resource_keeps_zero_and_rejects_other_identity(self):
        raw = {
            "data": {
                "type": "employer",
                "id": 31,
                "attributes": {"login": "client", "rating": 0},
                "relationships": {"reviews": {"data": []}},
            }
        }
        record = api_resources.parse(
            json.dumps(raw).encode(), api_resources.BASE + "/employers/31"
        ).records[0]
        self.assertEqual(record.data, raw["data"])
        with self.assertRaisesRegex(ParseError, "identity_mismatch"):
            api_resources.parse(json.dumps(raw).encode(), api_resources.BASE + "/employers/32")

    def test_shot_database_does_not_accept_common_store(self):
        from fl_curiosity.store import Store
        from fl_curiosity.freelancehunt.legacy.save_files import prepare_database

        with tempfile.TemporaryDirectory(dir=STATE_TESTS) as temp:
            path = Path(temp) / "marketplaces.sqlite"
            store = Store(path)
            store.close()
            with self.assertRaisesRegex(ValueError, "separate Freelancehunt"):
                prepare_database(path)


if __name__ == "__main__":
    unittest.main()
