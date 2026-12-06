from pathlib import Path
from contextlib import closing
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from fl_curiosity import freelancehunt
from fl_curiosity.model import BlockedError, Page, ParseError, Record, Request
from fl_curiosity.runner import collect
from fl_curiosity.store import LostClaim, Store
from fl_curiosity.transport import HTTPFailure, HubTransport, validate_url
from fl_curiosity.tests.paths import CORE_FIXTURES, STATE_TESTS


class CoreTests(unittest.TestCase):
    def setUp(self):
        root = STATE_TESTS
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
        fixture = CORE_FIXTURES / "fh-listing.json"
        body = fixture.read_bytes()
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

    def test_restart_returns_running_tasks_at_once_and_old_worker_cannot_commit(self):
        run = self.store.start("freelancehunt", self.source)
        old = self.store.claim(run, "dead")
        # A running task never expires on its own; only the next start returns it.
        self.assertIsNone(self.store.claim(run, "new", now=time.time() + 10**6))
        self.store.reset_running([run])
        task = self.store.claim(run, "new")
        self.assertEqual(old["id"], task["id"])
        with self.assertRaises(LostClaim):
            self.store.finish(old, Page([], []), b"")
        self.store.finish(task, Page([], []), b"")
        self.assertEqual("complete", self.store.summary(run)["status"])

    def test_collect_takes_a_killed_runs_task_without_waiting(self):
        run = self.store.start("freelancehunt", self.source)
        self.store.claim(run, "killed")

        class Transport:
            solves = 0

            def get(self, url):
                return b"page", 200, url

        class Adapter:
            NAME = "freelancehunt"
            DOMAINS = freelancehunt.DOMAINS

            @staticmethod
            def parse(body, url, kind):
                return Page([], [])

        started = time.monotonic()
        collect(self.store, Adapter, Transport(), source_url=self.source, run_id=run, pause=0)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual("complete", self.store.summary(run)["status"])

    def test_failure_waits_for_one_retry_rule_and_only_gone_is_final(self):
        from fl_curiosity.store import RETRY_PAUSES, retry_pause

        self.assertEqual([60, 300, 1800, 7200, 86400, 86400], [retry_pause(n) for n in range(1, 7)])
        run, task = self.task()
        before = time.time()
        self.store.fail(task, "challenge", body=b"blocked", status_code=403)
        row = self.store.db.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
        self.assertEqual(("pending", "challenge"), (row["status"], row["error"]))
        self.assertGreaterEqual(row["ready_at"], before + RETRY_PAUSES[0])
        self.assertEqual("pending", self.store.summary(run)["status"])
        self.assertIsNone(self.store.claim(run, "other"))
        retry = self.store.claim(run, "other", now=row["ready_at"])
        self.assertEqual(2, retry["attempts"])
        self.store.fail(retry, "HTTP 404", status_code=404)
        self.assertEqual(
            "failed",
            self.store.db.execute("SELECT status FROM tasks WHERE id=?", (task["id"],)).fetchone()[
                0
            ],
        )
        self.assertEqual("complete", self.store.summary(run)["status"])
        self.store.start("freelancehunt", self.source, run_id=run, retry_failed=True)
        self.assertIsNotNone(self.store.claim(run, "again"))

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

    def test_runner_block_preserves_body_and_waits_for_retry(self):
        class Transport:
            def get(self, url):
                raise HTTPFailure("HTTP 403", body=b"challenge", status_code=403, blocked=True)

        result = collect(self.store, freelancehunt, Transport(), pause=0)
        self.assertEqual("pending", result["status"])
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

        class Gateway:
            def __init__(self):
                self.created = []
                self.closed = []

            def create_session(self, site, *, ttl_seconds=900, domains=()):
                self.created.append((site, ttl_seconds, domains))
                return {
                    "session_id": "lease1",
                    "site": site,
                    "route": "fixture-provider",
                    "exit_ip": "8.8.8.8",
                    "expires_at": time.time() + 900,
                    "proxy_url": "http://lease1:p@127.0.0.1:1234",
                    "cookies": [],
                    "user_agent": "Initial Agent",
                }

            def check_session(self, session_id, *, url, status, headers=None, body=""):
                if b"Challenge" in body:
                    return {
                        "action": "continue",
                        "reason": "solved",
                        "cookies": [
                            {"name": "cf_clearance", "value": "solution", "domain": ".upwork.com"}
                        ],
                        "user_agent": "Solver Agent",
                    }
                return {"action": "continue", "reason": "clean"}

            def close_session(self, identity):
                self.closed.append(identity)
                return {"closed": True}

        gateway, http = Gateway(), Session()
        with patch("fl_curiosity.transport.requests.Session", return_value=http):
            with HubTransport(
                ("www.upwork.com",), gateway=gateway, use_session=True, solve_challenges=True
            ) as transport:
                body, _, _ = transport.get("https://www.upwork.com/jobs/~123")
                self.assertEqual(b"<main>data</main>", body)
        self.assertEqual(1, len(gateway.created))
        self.assertEqual("Solver Agent", http.headers["User-Agent"])
        self.assertEqual(["lease1"], gateway.closed)

    def test_latest_monitor_rechecks_first_page_without_advancing_old_queue(self):
        from contextlib import redirect_stdout
        import io
        from types import SimpleNamespace
        from fl_curiosity.__main__ import main

        source = "https://www.upwork.com/nx/search/jobs/?sort=recency&page=1"
        next_page = source.replace("page=1", "page=2")
        for latest in (False, True):
            with self.subTest(latest=latest):
                calls = []

                class Transport:
                    solves = 0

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
                    patch("fl_curiosity.__main__.HubTransport", Transport),
                    patch("fl_curiosity.__main__.time.monotonic", side_effect=[0, 31]),
                    patch("fl_curiosity.__main__.importlib.import_module", return_value=adapter),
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

    def test_latest_monitor_retries_every_challenge_outcome(self):
        from contextlib import redirect_stdout
        import io
        from types import SimpleNamespace
        from fl_curiosity.__main__ import main

        source = "https://www.upwork.com/nx/search/jobs/?sort=recency&page=1"
        outcomes = (
            ("Browser challenge", True),
            ("Not enough lease lifetime for solver", True),
            ("Solver failed: SolverError: ERROR_CAPTCHA_UNSOLVABLE", True),
            ("Solver failed: SolverError: ERROR_NO_SLOT_AVAILABLE", True),
            ("Solver failed: SolverUnsettled", True),
            ("Solver failed: SolverError: ERROR_ZERO_BALANCE", True),
            ("Solver failed: SolverError: ERROR_KEY_DOES_NOT_EXIST", True),
        )
        for index, (error, retry) in enumerate(outcomes):
            with self.subTest(error=error):
                calls = []

                class Transport:
                    solves = 0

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
                    patch("fl_curiosity.__main__.HubTransport", Transport),
                    patch("fl_curiosity.__main__.time.monotonic", side_effect=[0, 31]),
                    patch("fl_curiosity.__main__.importlib.import_module", return_value=adapter),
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

    def test_latest_monitor_closes_gateway_sessions_between_cycles(self):
        from contextlib import redirect_stdout
        import io
        import json
        from types import SimpleNamespace
        from fl_curiosity.__main__ import main

        source = "https://www.upwork.com/nx/search/jobs/?sort=recency&page=1"
        clock = [1000.0]
        events = []
        sessions = []

        class Gateway:
            def __init__(self):
                self.calls = 0

            def fetch(self, url, *, key=None):
                self.calls += 1
                events.append(("fetch", clock[0], str(self.calls)))
                if self.calls == 1:
                    raise HTTPFailure(
                        "Browser challenge",
                        body=b"<title>Challenge - Upwork</title>",
                        status_code=403,
                        blocked=True,
                        permanent=True,
                    )
                return {
                    "status": 200,
                    "url": url,
                    "headers": {},
                    "text": "ok",
                    "route": "fixture-provider",
                    "exit_ip": "8.8.8.8",
                    "solved": True,
                }

        def sleep(seconds):
            clock[0] += seconds

        adapter = SimpleNamespace(
            NAME="upwork",
            DOMAINS=("www.upwork.com",),
            start_url=lambda query: source,
            parse=lambda *args: Page([Record("1", "job", "New job", source)], []),
        )
        stdout = io.StringIO()
        gateway = Gateway()
        with (
            patch("fl_curiosity.transport.GatewayClient", return_value=gateway),
            patch("time.monotonic", side_effect=lambda: clock[0]),
            patch("time.time", side_effect=lambda: 1000000 + clock[0]),
            patch("time.sleep", side_effect=sleep),
            patch("fl_curiosity.__main__.importlib.import_module", return_value=adapter),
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
                    "2",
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
        self.assertEqual([("fetch", 1000.0, "1"), ("fetch", 1030.0, "2")], events)
        results = [json.loads(line) for line in stdout.getvalue().splitlines()]
        summaries = [row for row in results if "requests_this_invocation" in row]
        self.assertEqual(["pending", "complete"], [row["status"] for row in summaries])
        self.assertEqual([0, 1], [row["observed_records"] for row in summaries])

    def test_monitor_stop_file_prevents_any_network(self):
        from contextlib import redirect_stdout
        import io
        from fl_curiosity.__main__ import main

        stop = Path(self.tmp.name) / "stop"
        stop.write_text("stop", encoding="utf-8")
        with (
            patch("fl_curiosity.__main__.HubTransport") as transport,
            redirect_stdout(io.StringIO()),
        ):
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

    def test_gateway_error_keeps_domain_allowlist_and_hides_credentials(self):
        from fl_curiosity.gateway import GatewayError

        class Gateway:
            def fetch(self, *args, **kwargs):
                raise GatewayError(400, "unknown_site", retryable=False)

        with HubTransport(
            ("www.upwork.com",), gateway=Gateway(), solve_challenges=True
        ) as transport:
            with self.assertRaises(HTTPFailure) as caught:
                transport.get("https://www.upwork.com/")
            self.assertIn("unknown_site", str(caught.exception))
            with self.assertRaises(ParseError):
                validate_url("https://challenges.cloudflare.com/", transport.domains)


if __name__ == "__main__":
    unittest.main()
