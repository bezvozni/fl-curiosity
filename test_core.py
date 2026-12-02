from pathlib import Path
from contextlib import closing
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from . import freelancehunt
from .model import BlockedError, Page, ParseError, Record, Request
from .runner import collect
from .store import LostClaim, Store
from .transport import HTTPFailure, HubTransport, validate_url


class CoreTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).parent / "state/tests"
        root.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=root)
        self.path = Path(self.tmp.name) / "test.sqlite"
        self.store = Store(self.path)
        self.source = freelancehunt.start_url()

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def task(self):
        run = self.store.start("freelancehunt", self.source)
        return run, self.store.claim(run, "worker")

    def test_real_freelancehunt_response_and_repeat_no_duplicates(self):
        body = (Path(__file__).parent.parent / "recovery/fh-listing.json").read_bytes()
        page = freelancehunt.parse(body, self.source)
        self.assertEqual(50, len(page.records))
        self.assertEqual("1665781", page.records[0].id)
        self.assertEqual(1, len(page.followups))
        for _ in range(2):
            run, task = self.task()
            self.store.finish(task, page, body, follow=False)
            self.assertEqual("complete", self.store.summary(run)["status"])
        self.assertEqual(50, self.store.db.execute("SELECT COUNT(*) FROM records").fetchone()[0])
        self.assertEqual(
            100, self.store.db.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        )

    def test_rollback_records_response_and_completion_together(self):
        run, task = self.task()
        records = [
            Record("1", "project", "valid", self.source),
            Record("2", "project", "", self.source),
        ]
        with self.assertRaises(ParseError):
            self.store.finish(task, Page(records, []), b"body")
        self.assertEqual(0, self.store.db.execute("SELECT COUNT(*) FROM records").fetchone()[0])
        self.assertEqual(0, self.store.db.execute("SELECT COUNT(*) FROM responses").fetchone()[0])
        self.assertEqual("running", self.store.db.execute("SELECT status FROM tasks").fetchone()[0])

    def test_expired_claim_recovered_and_stale_worker_cannot_commit(self):
        run = self.store.start("freelancehunt", self.source)
        old = self.store.claim(run, "dead", seconds=1, now=time.time() - 5)
        task = self.store.claim(run, "new")
        with self.assertRaises(LostClaim):
            self.store.finish(old, Page([], []), b"")
        self.store.finish(task, Page([], []), b"")
        self.assertEqual("complete", self.store.summary(run)["status"])

    def test_failure_does_not_complete_and_explicit_retry(self):
        run, task = self.task()
        self.store.fail(task, "challenge", blocked=True, body=b"blocked", status_code=403)
        self.assertEqual("blocked", self.store.summary(run)["status"])
        self.assertEqual(run, self.store.start("freelancehunt", self.source))
        self.assertIsNone(self.store.claim(run, "other"))
        self.store.start("freelancehunt", self.source, retry_failed=True)
        self.assertIsNotNone(self.store.claim(run, "other"))

    def test_cross_platform_id_collision_and_detail_preserved(self):
        for platform in ("freelancehunt", "upwork"):
            run = self.store.start(platform, self.source)
            task = self.store.claim(run, platform)
            with self.store.db:
                self.store.db.execute("UPDATE tasks SET kind='detail' WHERE id=?", (task["id"],))
            self.store.finish(
                task,
                Page([Record("1", "project", "title", self.source, "full detail")], []),
                b"detail",
            )
        run, task = self.task()
        self.store.finish(
            task, Page([Record("1", "project", "new title", self.source, "short")], []), b"card"
        )
        self.assertEqual(2, self.store.db.execute("SELECT COUNT(*) FROM records").fetchone()[0])
        self.assertEqual(
            "full detail",
            self.store.db.execute(
                "SELECT description FROM records WHERE platform='freelancehunt'"
            ).fetchone()[0],
        )

    def test_resume_existing_frontier(self):
        run, task = self.task()
        next_url = self.source + "&page[number]=2"
        self.store.finish(task, Page([], [Request(next_url)]), b"page1")
        self.store.close()
        self.store = Store(self.path)
        self.assertEqual(run, self.store.start("freelancehunt", self.source))
        task = self.store.claim(run, "resumed")
        self.assertEqual(next_url, task["url"])

    def test_pagination_loop_rolls_back(self):
        run, task = self.task()
        with self.assertRaises(ParseError):
            self.store.finish(task, Page([], [Request(self.source)]), b"loop")
        self.assertEqual(0, self.store.db.execute("SELECT COUNT(*) FROM responses").fetchone()[0])

    def test_refuse_existing_foreign_database(self):
        path = Path(self.tmp.name) / "foreign.sqlite"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE valuable(value)")
        with self.assertRaises(ValueError):
            Store(path)
        with closing(sqlite3.connect(path)) as db:
            self.assertIsNone(
                db.execute(
                    "SELECT name FROM sqlite_master WHERE name='collector_schema'"
                ).fetchone()
            )

    def test_reject_error_json_bad_resource_and_unsafe_next(self):
        for body in (
            b'{"errors":[]}',
            b'{"data":[{}]}',
            b'{"data":[],"links":{"next":"https://evil.test/v2/projects"}}',
        ):
            with self.assertRaises(ParseError):
                freelancehunt.parse(body, self.source)

    def test_urls_no_external_or_credentials(self):
        for url in (
            "http://api.freelancehunt.com/v2/projects",
            "https://api.freelancehunt.com.evil.test/",
            "https://user:password@api.freelancehunt.com/v2/projects",
            "https://api.freelancehunt.com:444/",
        ):
            with self.assertRaises(ParseError):
                validate_url(url, freelancehunt.DOMAINS)

    def test_runner_block_preserves_body_and_stops(self):
        class Transport:
            def get(self, url):
                raise HTTPFailure("HTTP 403", body=b"challenge", status_code=403, blocked=True)

        result = collect(self.store, freelancehunt, Transport(), pause=0)
        self.assertEqual("blocked", result["status"])
        self.assertEqual(1, result["requests_this_invocation"])
        self.assertEqual(
            b"challenge", self.store.db.execute("SELECT body FROM responses").fetchone()[0]
        )

    def test_no_direct_fallback_when_hub_fails(self):
        class Hub:
            def acquire(self, **kwargs):
                raise RuntimeError("unavailable")

        with HubTransport(freelancehunt.DOMAINS, hub=Hub()) as transport:
            with self.assertRaises(RuntimeError):
                transport.get(self.source)
            self.assertIsNone(transport.http)

    def test_lease_ttl_defaults_to_900_and_is_configurable(self):
        requested = []

        class Hub:
            def acquire(self, **kwargs):
                requested.append(kwargs["ttl_seconds"])
                raise RuntimeError("unavailable")

        for options, expected in (({}, 900), ({"ttl_seconds": 3600}, 3600)):
            with HubTransport(freelancehunt.DOMAINS, hub=Hub(), **options) as transport:
                with self.assertRaises(RuntimeError):
                    transport.get(self.source)
        self.assertEqual([900, 3600], requested)
        for invalid in (59, 3601, 900.0, "900", True):
            with self.assertRaisesRegex(ValueError, "invalid_lease_ttl"):
                HubTransport(freelancehunt.DOMAINS, hub=Hub(), ttl_seconds=invalid)

    def test_http_response_without_context_manager_is_closed(self):
        class Response:
            status_code = 200
            headers = {}
            closed = False

            def iter_content(self, chunk_size):
                yield b"body"

            def close(self):
                self.closed = True

        response = Response()

        class Session:
            def get(self, *args, **kwargs):
                return response

        transport = HubTransport(freelancehunt.DOMAINS, hub=object())
        transport.http = Session()
        with patch.object(transport, "_open"):
            self.assertEqual((b"body", 200, self.source), transport.get(self.source))
        self.assertTrue(response.closed)

    def test_failed_detail_does_not_stop_other_tasks(self):
        class Adapter:
            NAME = "test"
            DOMAINS = freelancehunt.DOMAINS

            @staticmethod
            def start_url(query):
                return freelancehunt.start_url()

            @staticmethod
            def parse(body, url, kind):
                if kind == "listing":
                    return Page(
                        [],
                        [
                            Request(url + "&item=removed", "detail"),
                            Request(url + "&item=valid", "detail"),
                        ],
                    )
                return Page([Record("1", "project", "Valid", url)], [])

        class Transport:
            def get(self, url):
                if url.endswith("removed"):
                    raise HTTPFailure("HTTP 404", status_code=404, permanent=True)
                return b"body", 200, url

        result = collect(self.store, Adapter, Transport(), max_requests=3, pause=0)
        self.assertEqual({"done": 2, "failed": 1}, result["tasks"])
        self.assertEqual(1, result["records"])

    def test_discovery_run_is_independent_from_detail_backlog(self):
        full = self.store.start("freelancehunt", self.source, scope="full")
        discovery = self.store.start("freelancehunt", self.source, scope="discovery")
        self.assertNotEqual(full, discovery)
        self.assertEqual(
            discovery, self.store.start("freelancehunt", self.source, scope="discovery")
        )

    def test_listing_frontier_claimed_before_details(self):
        run, task = self.task()
        self.store.finish(
            task,
            Page(
                [],
                [
                    Request(self.source + "&id=1", "detail"),
                    Request(self.source + "&page[number]=2"),
                ],
            ),
            b"body",
        )
        self.assertEqual("listing", self.store.claim(run, "next")["kind"])

    def test_solver_reuses_exact_lease_cookies_and_user_agent(self):
        class Hub:
            calls = []
            released = []

            def acquire(self, **kwargs):
                self.calls.append(kwargs)
                self.route = {
                    "lease_id": "lease1",
                    "provider": "fixture-provider",
                    "local_proxy_url": "http://lease1:p@127.0.0.1:1234",
                    "external_proxy_url": "http://lease1:p@example.test:7777",
                    "expires_at": time.time() + 900,
                    "session_report": {
                        "exit_ip": "8.8.8.8",
                        "session_id": "lease1",
                        "issued": True,
                    },
                    "allowed_domains": list(kwargs["allowed_domains"]),
                }
                return self.route

            def release(self, identity):
                self.released.append(identity)

            def call(self, method, path):
                if (method, path) != ("GET", "/v1/leases/lease1"):
                    raise AssertionError("Unexpected fixture Hub operation")
                return self.route

        class Response:
            status_code = 200
            headers = {}

            def __init__(self, body):
                self.body = body
                self.text = body.decode()

            def iter_content(self, **kwargs):
                yield self.body

            def close(self):
                pass

        class Cookies:
            values = []

            def set(self, *args, **kwargs):
                self.values.append((args, kwargs))

        class Session:
            headers = {}
            cookies = Cookies()
            targets = 0
            trust_env = False
            proxies = dict.fromkeys(("http", "https"), "http://lease1:p@127.0.0.1:1234")

            def get(self, url, **kwargs):
                if "ipify" in url:
                    return Response(b"8.8.8.8")
                self.targets += 1
                return Response(
                    b"<title>Challenge - Upwork</title>"
                    if self.targets == 1
                    else b"<main>data</main>"
                )

            def close(self):
                pass

        class Solver:
            timeout = 10
            domains = ("www.upwork.com",)
            proxy_domains = ("px-cdn.net",)
            calls = []

            def solve(self, url, proxy):
                self.calls.append((url, proxy))
                return {
                    "cookies": {"cf_clearance": "solution"},
                    "user_agent": "Solver Agent",
                    "expires_in": 11,
                }

        hub, solver, http = Hub(), Solver(), Session()
        with patch("fl_parsing.transport.requests.Session", return_value=http):
            with HubTransport(("www.upwork.com",), hub=hub, solver=solver) as transport:
                body, _, _ = transport.get("https://www.upwork.com/jobs/~123")
                self.assertEqual(b"<main>data</main>", body)
        self.assertEqual(1, len(hub.calls))
        self.assertTrue(hub.calls[0]["external"])
        for host in ("client.px-cdn.net", "collector-pxk3bezzfo.px-cdn.net"):
            self.assertTrue(
                any(
                    host == domain or host.endswith("." + domain)
                    for domain in hub.calls[0]["allowed_domains"]
                ),
                host,
            )
        self.assertEqual("http://lease1:p@example.test:7777", solver.calls[0][1])
        self.assertEqual("Solver Agent", http.headers["User-Agent"])
        self.assertEqual(["lease1"], hub.released)

    def test_latest_monitor_rechecks_first_page_without_advancing_old_queue(self):
        from contextlib import redirect_stdout
        import io
        from types import SimpleNamespace
        from .__main__ import main

        source = "https://www.upwork.com/nx/search/jobs/?sort=recency&page=1"
        next_page = source.replace("page=1", "page=2")
        for latest in (False, True):
            with self.subTest(latest=latest):
                calls = []

                class Transport:
                    solves = 0
                    claim_seconds = 120

                    def __init__(self, *args, **kwargs):
                        pass

                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        pass

                    def get(self, url):
                        calls.append(url)
                        return str(len(calls)).encode(), 200, url

                def parse(body, url, kind):
                    return Page(
                        [Record(body.decode(), "job", "Fresh job", source)],
                        [Request(next_page)] if url == source else [],
                    )

                adapter = SimpleNamespace(
                    NAME="upwork",
                    DOMAINS=("www.upwork.com",),
                    start_url=lambda query: source,
                    parse=parse,
                )
                database = Path(self.tmp.name) / ("latest.sqlite" if latest else "ordinary.sqlite")
                arguments = [
                    "--db",
                    str(database),
                    "monitor",
                    "upwork",
                    "--cycles",
                    "2",
                    "--interval",
                    "30",
                    "--pause",
                    "0",
                    "--max-requests",
                    "1",
                ] + (["--latest-only"] if latest else [])
                with (
                    patch("fl_parsing.__main__.HubTransport", Transport),
                    patch("fl_parsing.__main__.time.monotonic", side_effect=[0, 31]),
                    patch("fl_parsing.__main__.importlib.import_module", return_value=adapter),
                    redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(0, main(arguments))
                self.assertEqual([source, source if latest else next_page], calls)
                with closing(sqlite3.connect(database)) as db:
                    self.assertEqual(
                        2 if latest else 1, db.execute("SELECT count(*) FROM runs").fetchone()[0]
                    )
                    self.assertEqual(2, db.execute("SELECT count(*) FROM records").fetchone()[0])
                    self.assertEqual(
                        0,
                        db.execute("SELECT count(*) FROM tasks WHERE status!='done'").fetchone()[0],
                    )

    def test_latest_monitor_retries_only_known_challenge_outcomes(self):
        from contextlib import redirect_stdout
        import io
        from types import SimpleNamespace
        from .__main__ import main

        source = "https://www.upwork.com/nx/search/jobs/?sort=recency&page=1"
        outcomes = (
            ("Browser challenge", True),
            ("Not enough lease lifetime for solver", True),
            ("Solver failed: SolverError: ERROR_CAPTCHA_UNSOLVABLE", True),
            ("Solver failed: SolverError: ERROR_NO_SLOT_AVAILABLE", True),
            ("Solver failed: SolverUnsettled", False),
            ("Solver failed: SolverError: ERROR_ZERO_BALANCE", False),
            ("Solver failed: SolverError: ERROR_KEY_DOES_NOT_EXIST", False),
        )
        for index, (error, retry) in enumerate(outcomes):
            with self.subTest(error=error):
                calls = []

                class Transport:
                    solves = 0
                    claim_seconds = 120

                    def __init__(self, *args, **kwargs):
                        pass

                    def __enter__(self):
                        return self

                    def __exit__(self, *args):
                        pass

                    def get(self, url):
                        calls.append(url)
                        if len(calls) == 1:
                            raise HTTPFailure(error, blocked=True, permanent=True)
                        return b"ok", 200, url

                adapter = SimpleNamespace(
                    NAME="upwork",
                    DOMAINS=("www.upwork.com",),
                    start_url=lambda query: source,
                    parse=lambda *args: Page([Record("1", "job", "New job", source)], []),
                )
                with (
                    patch("fl_parsing.__main__.HubTransport", Transport),
                    patch("fl_parsing.__main__.time.monotonic", side_effect=[0, 31]),
                    patch("fl_parsing.__main__.importlib.import_module", return_value=adapter),
                    redirect_stdout(io.StringIO()),
                ):
                    result = main(
                        [
                            "--db",
                            str(Path(self.tmp.name) / f"challenge-{index}.sqlite"),
                            "monitor",
                            "upwork",
                            "--latest-only",
                            "--retry-failed",
                            "--cycles",
                            "2",
                            "--interval",
                            "30",
                            "--pause",
                            "0",
                            "--max-requests",
                            "1",
                        ]
                    )
                self.assertEqual(0 if retry else 2, result)
                self.assertEqual(2 if retry else 1, len(calls))

    def test_latest_monitor_waits_releases_short_leases_then_solves_on_sufficient_lease(self):
        from contextlib import redirect_stdout
        import io
        import json
        from types import SimpleNamespace
        from .__main__ import main

        source = "https://www.upwork.com/nx/search/jobs/?sort=recency&page=1"
        clock = [1000.0]
        events = []
        sessions = []
        solver_calls = []
        lifetimes = iter((319, 319, 320))

        class Hub:
            def acquire(self, **kwargs):
                identity = str(len(sessions) + 1)
                events.append(("acquire", clock[0], identity))
                self.route = {
                    "lease_id": identity,
                    "provider": "fixture-provider",
                    "local_proxy_url": f"http://{identity}:p@127.0.0.1:1234",
                    "external_proxy_url": f"http://{identity}:p@example.test:7777",
                    "expires_at": 1000000 + clock[0] + next(lifetimes),
                    "session_report": {
                        "exit_ip": "8.8.8.8",
                        "session_id": identity,
                        "issued": True,
                    },
                    "allowed_domains": list(kwargs["allowed_domains"]),
                }
                return self.route

            def release(self, identity):
                events.append(("release", clock[0], identity))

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

            def iter_content(self, **kwargs):
                yield self.body

            def close(self):
                pass

        class Session:
            def __init__(self, **kwargs):
                self.headers = {}
                self.cookies = SimpleNamespace(set=lambda *args, **kwargs: None)
                self.trust_env = kwargs["trust_env"]
                self.proxies = kwargs["proxies"]
                self.targets = 0
                sessions.append(self)

            def get(self, url, **kwargs):
                if "ipify" in url:
                    return Response(b"8.8.8.8")
                self.targets += 1
                return Response(
                    b"<title>Challenge - Upwork</title>" if self.targets == 1 else b"ok"
                )

            def close(self):
                events.append(("close", clock[0], str(sessions.index(self) + 1)))

        class Solver:
            timeout = 240
            domains = ("www.upwork.com",)
            proxy_domains = ()

            def __init__(self, key):
                pass

            def solve(self, url, proxy):
                solver_calls.append((url, proxy))
                return {
                    "cookies": {"cf_clearance": "fixture"},
                    "user_agent": "Solver Agent",
                    "expires_in": 600,
                }

        def sleep(seconds):
            clock[0] += seconds

        adapter = SimpleNamespace(
            NAME="upwork",
            DOMAINS=("www.upwork.com",),
            start_url=lambda query: source,
            parse=lambda *args: Page([Record("1", "job", "New job", source)], []),
        )
        hub = Hub()
        stdout = io.StringIO()
        with (
            patch("fl_parsing.transport.VPNHubClient", return_value=hub),
            patch("fl_parsing.transport.requests.Session", Session),
            patch("session_provider.create_solver", side_effect=lambda target: Solver("fixture")),
            patch("time.monotonic", side_effect=lambda: clock[0]),
            patch("time.time", side_effect=lambda: 1000000 + clock[0]),
            patch("time.sleep", side_effect=sleep),
            patch("fl_parsing.__main__.importlib.import_module", return_value=adapter),
            redirect_stdout(stdout),
        ):
            result = main(
                [
                    "--db",
                    str(Path(self.tmp.name) / "lease-monitor.sqlite"),
                    "monitor",
                    "upwork",
                    "--latest-only",
                    "--retry-failed",
                    "--cycles",
                    "3",
                    "--interval",
                    "30",
                    "--pause",
                    "0",
                    "--max-requests",
                    "1",
                    "--solve-challenges",
                ]
            )
        self.assertEqual(0, result)
        self.assertEqual(1, len(solver_calls))
        self.assertEqual([1, 1, 2], [session.targets for session in sessions])
        self.assertEqual(
            [
                ("acquire", 1000, "1"),
                ("close", 1000, "1"),
                ("release", 1000, "1"),
                ("acquire", 1030, "2"),
                ("close", 1030, "2"),
                ("release", 1030, "2"),
                ("acquire", 1060, "3"),
                ("close", 1060, "3"),
                ("release", 1060, "3"),
            ],
            events,
        )
        results = [json.loads(line) for line in stdout.getvalue().splitlines()]
        summaries = [row for row in results if "requests_this_invocation" in row]
        self.assertEqual(["blocked", "blocked", "complete"], [row["status"] for row in summaries])
        self.assertEqual([0, 0, 1], [row["observed_records"] for row in summaries])

    def test_monitor_stop_file_prevents_any_network(self):
        from contextlib import redirect_stdout
        import io
        from .__main__ import main

        stop = Path(self.tmp.name) / "stop"
        stop.write_text("stop", encoding="utf-8")
        with patch("fl_parsing.__main__.HubTransport") as transport, redirect_stdout(io.StringIO()):
            result = main(
                [
                    "--db",
                    str(Path(self.tmp.name) / "monitor.sqlite"),
                    "monitor",
                    "freelancehunt",
                    "--stop-file",
                    str(stop),
                ]
            )
        self.assertEqual(0, result)
        transport.assert_not_called()

    def test_solver_error_reports_provider_code_without_private_exception_text(self):
        from session_provider import SolverError

        for detail in ("ERROR_PROXY_CONNECTION_FAILED", "PRIVATE_VALUE", {"key": "private"}):

            class Solver:
                timeout = 10
                domains = ("www.upwork.com",)
                proxy_domains = ()
                terminal_errors = frozenset({"ERROR_PROXY_CONNECTION_FAILED"})

                def solve(self, *args):
                    raise SolverError("http://private:password@example.test", provider_error=detail)

            from .test_managed_transport import HTTP, Hub

            hub = Hub()
            transport = HubTransport(("www.upwork.com",), hub=hub, solver=Solver())
            transport.route = hub.route
            transport.route["allowed_domains"] = ["www.upwork.com", "api.ipify.org"]
            transport.http = HTTP(hub.route)
            transport.deadline = time.monotonic() + 900
            transport._challenge_response = (
                b"<title>Challenge - Upwork</title>",
                403,
                "https://www.upwork.com/",
                {},
            )
            with self.assertRaises(HTTPFailure) as caught:
                transport._solve("https://www.upwork.com/")
            if detail == "ERROR_PROXY_CONNECTION_FAILED":
                self.assertIn(detail, str(caught.exception))
            self.assertNotIn("PRIVATE_VALUE", str(caught.exception))
            self.assertNotIn("private", str(caught.exception))
            self.assertNotIn("password", str(caught.exception))
            self.assertNotIn("example.test", str(caught.exception))

    def test_real_solvers_allow_protection_assets_without_widening_parser_targets(self):
        from session_provider import CaptchaAISolver, ImpulseSolver

        for solver_type, asset in (
            (CaptchaAISolver, "challenges.cloudflare.com"),
            (ImpulseSolver, "client.px-cdn.net"),
        ):
            solver = solver_type("test-key")
            acquired = []

            class Hub:
                def acquire(self, **kwargs):
                    acquired.append(kwargs)
                    return {"lease_id": "test", "local_proxy_url": "http://u:p@127.0.0.1:1234"}

                def release(self, *args):
                    pass

            with patch("fl_parsing.transport.requests.Session"):
                with HubTransport(solver.domains, hub=Hub(), solver=solver) as transport:
                    transport._open()
                    self.assertTrue(
                        any(
                            asset == d or asset.endswith("." + d)
                            for d in acquired[0]["allowed_domains"]
                        ),
                        asset,
                    )
                    with self.assertRaises(ParseError):
                        validate_url("https://" + asset + "/", transport.domains)
            solver.session.close()


if __name__ == "__main__":
    unittest.main()
