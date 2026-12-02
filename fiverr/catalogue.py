"""Resume a public Fiverr catalogue crawl and download its observed media through Hub."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import threading
import time
import uuid

from requests import Response

from .. import telemetry
from ..artifacts import read_json, run_lock, write_json
from ..parallel import execute_queue
from ..runner import collect, wait_for_maintenance
from ..network import get as hub_get
from ..transport import HTTPFailure, HubTransport
from . import fiverr_observations as observations
from . import parser
from . import fiverr_resources
from .captcha_routes import CaptchaOnlyHubClient
from .campaign import category_urls as campaign_urls, validate_plan
from .fiverr_contracts import RAW, VERSION, artifact_path, save_artifact
from .fiverr_gig_writer import save_gig
from .fiverr_media import ALLOWED_HOSTS, download, quarantined_urls
from .fiverr_producer_registry import register_parser
from .scope import CategoryScope, ScopedStore, existing_detail_task, validate_categories
from .rankings import CampaignParser, RankingStore

DIRECTORY = "https://www.fiverr.com/categories"
SUCCESS = ("downloaded", "reused_in_run", "reused_cached")
# Last verified size/mtime/SHA-256 of each stored file; a full re-hash runs daily.
VERIFIED_INDEX = "files-verified.json"
FULL_VERIFY_SECONDS = 24 * 3600
SAFE_ADMISSION_RETRIES = {
    "Solver failed: SolverAdmissionBlocked": 60,
    "Solver failed: SolverSubmissionWindowTooShort": 30,
    "Solver failed: SolverCredentialsUnavailable": 60,
    # The transport raises this only when no paid submission started.
    "Solver failed: ResourceSessionError before submission": 60,
}
CONFIRMED_TERMINAL_FAILURE = "Solver failed: SolverError: impulse_task_terminal_failure"
CONFIRMED_TERMINAL_RETRY_SECONDS = 30 * 60
# Known outcomes without an unsettled paid submission. Inside the selected scope
# they retry on a fresh lease with a growing delay instead of staying blocked.
SCOPED_KNOWN_RETRIES = {
    "Not enough lease lifetime for solver": 60,
    "Browser challenge": 30 * 60,
}
SCOPED_KNOWN_RETRY_MAX_SECONDS = 24 * 3600
UNRESOLVED_SOLVER_ATTEMPT = "Solver failed: SolverAttemptUnresolved"
TRANSIENT_NETWORK_ERRORS = frozenset(
    {
        "TimeoutError",
        "Timeout",
        "ConnectTimeout",
        "ReadTimeout",
        "ConnectionError",
        "ConnectionResetError",
        "ConnectionAbortedError",
        "RequestException",
        "BrokenPipeError",
        "RemoteDisconnected",
        "IncompleteRead",
        "ChunkedEncodingError",
        "DNSError",
        "ProxyError",
        "Request exceeded total time limit",
        "Response exceeded total time limit",
        "incomplete_body",
    }
)


def transient_network_error(error, status=None):
    """Recognize completed target GET failures without guessing solver/acquire outcomes."""
    if not isinstance(error, str):
        return False
    if error in TRANSIENT_NETWORK_ERRORS:
        return True
    for prefix in ("HTTP ", "http_"):
        if error.startswith(prefix) and len(error) == len(prefix) + 3:
            number = error[len(prefix) :]
            if number.isascii() and number.isdigit():
                return int(number) in (408, 429) or 500 <= int(number) <= 599
    return (
        error == "HTTPFailure"
        and type(status) is int
        and (status in (408, 429) or 500 <= status <= 599)
    )


def retry_delay(attempts):
    return min(300, 2 ** min(9, max(0, attempts - 1)))


def media_retry_delay(failures):
    """Short retries first; a file that keeps failing is retried hours apart, never dropped."""
    if failures <= 3:
        return retry_delay(failures)
    return min(6 * 3600, 300 * 2 ** min(10, failures - 3))


def catalogue_transport(*, solve_challenges=False):
    return HubTransport(parser.DOMAINS, solve_challenges=solve_challenges)


BINARY_MEDIA_TYPES = ("image/", "video/", "audio/", "application/pdf", "application/octet-stream")


def binary_media(headers):
    """True for a declared binary media body; HTML pages keep their challenge check."""
    for name, value in (headers or {}).items():
        if isinstance(name, str) and name.lower() == "content-type" and isinstance(value, str):
            return value.split(";")[0].strip().lower().startswith(BINARY_MEDIA_TYPES)
    return False


class MediaTransport(HubTransport):
    """Hub transport for Fiverr CDN files.

    The shared challenge check feeds the body to an HTML parser. Binary video
    bytes can contain "<![" and make that parser raise AssertionError after the
    whole body was already received. A successful binary media response is
    not an HTML challenge page; text responses are still checked as before.
    """

    @staticmethod
    def _protection(body, headers, *, url=None, status=200):
        if status in (200, 206) and binary_media(headers):
            return None
        return HubTransport._protection(body, headers, url=url, status=status)

    @staticmethod
    def _challenge(body, headers, *, url=None, status=200):
        return MediaTransport._protection(body, headers, url=url, status=status) == "challenge"


class MediaLeases:
    """Reuse one Hub lease per media thread within one download batch.

    A fresh lease for every file spent most of the media time on acquire and
    release. Each thread owns its transport; a failed or refused response
    drops that lease so the next file starts on a newly selected route.
    """

    def __init__(self, max_bytes):
        self.max_bytes = min(max_bytes, 256 * 1024 * 1024)
        self.local = threading.local()
        self.lock = threading.Lock()
        self.transports = []

    def _transport(self):
        transport = getattr(self.local, "transport", None)
        if transport is None:
            transport = MediaTransport(
                tuple(ALLOWED_HOSTS),
                site="fiverr",
                use_session=True,
                max_body_bytes=self.max_bytes,
            )
            transport.maintenance_wait_seconds = 0
            self.local.transport = transport
            with self.lock:
                self.transports.append(transport)
        return transport

    def _drop(self, transport):
        self.local.transport = None
        with self.lock:
            if transport in self.transports:
                self.transports.remove(transport)
        transport.close()

    def get(self, url, **options):
        transport = self._transport()
        failure = None
        try:
            body, status, effective = transport.get(url, headers=options.get("headers"))
        except HTTPFailure as error:
            self._drop(transport)
            if error.body is None:
                raise
            body, status, effective = error.body, error.status_code, url
            failure = {
                "type": "HTTPFailure",
                "status_code": status,
                "blocked": error.blocked,
                "permanent": error.permanent,
            }
        except BaseException:
            self._drop(transport)
            raise
        headers = dict(transport.last_headers)
        if failure is None and status in (401, 403, 429):
            self._drop(transport)
        response = Response()
        response._content = body
        response._content_consumed = True
        response.status_code = status
        response.url = effective
        response.encoding = "utf-8"
        response.headers.update(headers)
        response.parser_failure = failure
        return response

    def close(self):
        with self.lock:
            transports, self.transports = self.transports, []
        for transport in transports:
            try:
                transport.close()
            except Exception:
                pass


class Catalogue:
    """Own only this collection's queue, projections, files and checkpoint."""

    def __init__(
        self,
        directory,
        *,
        transport_factory=None,
        category_urls=None,
        campaign_plan=None,
        stop_on_protection=False,
    ):
        self.campaign_plan = validate_plan(campaign_plan) if campaign_plan is not None else None
        if self.campaign_plan is not None:
            if category_urls is not None:
                raise ValueError("campaign_and_category_are_exclusive")
            category_urls = campaign_urls(self.campaign_plan)
        self.category_urls = validate_categories(category_urls)
        self.scope = None
        self.stop_on_protection = stop_on_protection
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        manifest = self.directory / "collection.json"
        if not manifest.exists():
            if any(
                (self.directory / name).exists()
                for name in (
                    "queue.sqlite",
                    "observations.sqlite",
                    "raw",
                    "parsed",
                    "saved",
                    "files",
                )
            ):
                raise ValueError("catalogue_manifest_missing")
            write_json(manifest, {"version": 1, "id": uuid.uuid4().hex, "source": DIRECTORY})
        self.config = read_json(manifest)
        if self.config.get("version") != 1 or self.config.get("source") != DIRECTORY:
            raise ValueError("unsupported_catalogue_manifest")
        if not isinstance(self.config.get("id"), str) or not self.config["id"]:
            raise ValueError("invalid_catalogue_identity")
        existing = self.directory / "observations.sqlite"
        if existing.exists():
            with closing(sqlite3.connect(existing.as_uri() + "?mode=ro", uri=True)) as db:
                previous = db.execute(
                    "SELECT run_id FROM collection_runs WHERE kind='catalogue'"
                ).fetchall()
                if previous and previous != [(self.config["id"],)]:
                    raise ValueError("catalogue_manifest_identity_mismatch")
        self.queue = ScopedStore(self.directory / "queue.sqlite")
        self.rankings = (
            RankingStore(self.queue.db, self.campaign_plan)
            if self.campaign_plan is not None
            else None
        )
        self.adapter = (
            CampaignParser(self.campaign_plan) if self.campaign_plan is not None else parser
        )
        with self.queue.db:
            self.queue.db.execute(
                "CREATE INDEX IF NOT EXISTS catalogue_task_url ON tasks(url,kind)"
            )
            self.queue.db.execute(
                "CREATE INDEX IF NOT EXISTS catalogue_global_errors ON tasks(status,error)"
            )
            self.queue.db.execute(
                "CREATE INDEX IF NOT EXISTS catalogue_gig_observations "
                "ON observations(platform,kind,record_id)"
            )
            self.queue.db.execute(
                "CREATE TABLE IF NOT EXISTS catalogue_network_retries("
                "task_id INTEGER PRIMARY KEY REFERENCES tasks(id),"
                "attempts INTEGER NOT NULL,ready_at REAL NOT NULL)"
            )
        self.database = self.directory / "observations.sqlite"
        observations.initialize(self.database)
        self.queue.db.execute("ATTACH DATABASE ? AS details", (str(self.database),))
        with observations.connection(self.database) as db, db:
            fiverr_resources.initialize(db)
            register_parser(
                db,
                "fiverr_catalogue",
                "catalogue.py",
                "Каталог Fiverr",
                "Обходит публичные категории, сохраняет подробные гиги и наблюдаемые файлы.",
            )
            self.source_id = observations.ensure_source(
                db,
                "catalogue",
                self.config["id"],
                locator=DIRECTORY,
                provenance_description="Public Fiverr directory crawl through VPN Hub; observed data only.",
            )
            observations.ensure_run(
                db,
                self.config["id"],
                self.source_id,
                "catalogue",
                {**self.config, "producer_key": "fiverr_catalogue"},
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS catalogue_download_link "
                "ON download_events(media_link_id,finished_at)"
            )
            db.execute("CREATE INDEX IF NOT EXISTS catalogue_media_url ON media_links(url)")
            db.execute(
                "CREATE INDEX IF NOT EXISTS catalogue_portfolio_media_url "
                "ON portfolio_media_links(url)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS catalogue_portfolio_download_link "
                "ON portfolio_download_events(media_link_id,finished_at)"
            )
        self.prefix = "catalogue:" + self.config["id"] + ":"
        self.transport_factory = transport_factory or catalogue_transport
        self.requests_this_invocation = 0
        checkpoint = self.directory / "checkpoint.json"
        self.source_cursor = (
            read_json(checkpoint).get("source_cursor", 0) if checkpoint.exists() else 0
        )
        if type(self.source_cursor) is not int or self.source_cursor < 0:
            raise ValueError("invalid_catalogue_source_cursor")
        self.media_retry_at = {"gig": None, "portfolio": None}
        self.maintenance_reported_at = 0.0
        self.recover_transient_tasks()

    def report_maintenance(self, error):
        """Expose a silent pre-HTTP wait in the checkpoint, at most once a minute."""
        now = time.time()
        if now - self.maintenance_reported_at < 60:
            return
        self.maintenance_reported_at = now
        self.snapshot(
            "running",
            stop_reason=getattr(error, "detail", None) or getattr(error, "reason", None),
        )

    def close(self):
        self.queue.close()

    def stopped(self):
        return (self.directory / "stop.requested").exists()

    def recover_transient_tasks(self, task_id=None):
        """Defer known target or no-submit failures without clearing paid unknowns."""
        query = (
            "SELECT id,status,attempts,error,ready_at FROM tasks "
            "WHERE status IN ('pending','failed','blocked') AND owner IS NULL"
        )
        parameters = []
        if self.category_urls is not None:
            if self.scope is None:
                query += " AND url=?"
                parameters.append(DIRECTORY)
            else:
                query += (
                    " AND id IN (SELECT task_id FROM fiverr_category_scope_tasks WHERE scope_id=?)"
                )
                parameters.append(self.scope.scope_id)
        if task_id is not None:
            query += " AND id=?"
            parameters.append(task_id)
        rows = self.queue.db.execute(query, parameters).fetchall()
        changed = 0
        with self.queue.db:
            for row in rows:
                admission_delay = SAFE_ADMISSION_RETRIES.get(row["error"])
                if self.scope is not None and row["error"] == CONFIRMED_TERMINAL_FAILURE:
                    # A confirmed finished task may retry later on a fresh lease.
                    # It is not an unknown POST and never reuses the old context.
                    admission_delay = CONFIRMED_TERMINAL_RETRY_SECONDS
                if self.scope is not None and row["error"] in SCOPED_KNOWN_RETRIES:
                    admission_delay = min(
                        SCOPED_KNOWN_RETRY_MAX_SECONDS,
                        SCOPED_KNOWN_RETRIES[row["error"]]
                        * 2 ** min(10, max(0, row["attempts"] - 1)),
                    )
                if admission_delay is None and (
                    row["status"] == "blocked" or not transient_network_error(row["error"])
                ):
                    continue
                prior = self.queue.db.execute(
                    "SELECT attempts,ready_at FROM catalogue_network_retries WHERE task_id=?",
                    (row["id"],),
                ).fetchone()
                same_attempt = prior is not None and prior[0] == row["attempts"]
                ready_at = (
                    prior[1]
                    if same_attempt
                    else time.time() + max(admission_delay or 0, retry_delay(row["attempts"]))
                )
                if same_attempt and row["status"] == "pending" and row["ready_at"] >= ready_at:
                    continue
                if same_attempt:
                    ready_at = max(ready_at, row["ready_at"])
                updated = self.queue.db.execute(
                    "UPDATE tasks SET status='pending',ready_at=? "
                    "WHERE id=? AND attempts=? AND error=? AND owner IS NULL "
                    "AND status IN ('pending','failed','blocked')",
                    (ready_at, row["id"], row["attempts"], row["error"]),
                )
                if updated.rowcount:
                    self.queue.db.execute(
                        "INSERT INTO catalogue_network_retries VALUES(?,?,?) "
                        "ON CONFLICT(task_id) DO UPDATE SET "
                        "attempts=excluded.attempts,ready_at=excluded.ready_at",
                        (row["id"], row["attempts"], ready_at),
                    )
                    changed += 1
        return changed

    def wait_for_retry(self, seconds):
        """Bound each idle wait and keep STOP responsive without a task claim."""
        duration = min(300.0, max(0.2, seconds))
        deadline = time.monotonic() + duration
        with telemetry.waiting("повтор после сетевого сбоя", duration):
            while (remaining := deadline - time.monotonic()) > 0:
                if self.stopped():
                    return False
                time.sleep(min(0.2, remaining))
        return not self.stopped()

    def load_verified(self, now):
        """Return the trusted (size, mtime_ns, sha256) index, or None for a full check."""
        try:
            value = read_json(self.directory / VERIFIED_INDEX)
        except (OSError, ValueError):
            return None
        if (
            not isinstance(value, dict)
            or value.get("version") != 1
            or not isinstance(value.get("files"), dict)
            or not isinstance(value.get("full_at"), (int, float))
            or not 0 <= now - value["full_at"] < FULL_VERIFY_SECONDS
        ):
            return None
        return value

    def verify_files(self, now=None):
        """A historical success is not evidence that its local file still exists.

        Every file is checked for presence and size at each start. Its SHA-256
        is recomputed when its size or mtime differ from the last verified
        state, when the index is missing or invalid, and for every file at
        least once per FULL_VERIFY_SECONDS.
        """
        now = time.time() if now is None else now
        index = self.load_verified(now)
        known = {} if index is None else index["files"]
        verified = {}
        with observations.connection(self.database) as db:
            rows = db.execute(
                "SELECT local_path,file_sha256,MAX(byte_size) FROM ("
                "SELECT * FROM download_events UNION ALL SELECT * FROM portfolio_download_events) "
                "WHERE status IN (?,?,?) GROUP BY local_path,file_sha256",
                SUCCESS,
            )
            files_dir = self.directory / "files"
            for path, digest, size in rows:
                if self.stopped():
                    return False
                local = Path(path)
                if not local.is_file() and local.parent.name == "files":
                    relocated = files_dir / local.name
                    if relocated.is_file():
                        local = relocated
                if not local.is_file():
                    raise ValueError("catalogue_cache_missing_or_changed")
                stat = local.stat()
                if stat.st_size != size:
                    raise ValueError("catalogue_cache_missing_or_changed")
                entry = [stat.st_size, stat.st_mtime_ns, digest]
                if known.get(path) != entry and known.get(str(local)) != entry:
                    with local.open("rb") as handle:
                        if hashlib.file_digest(handle, "sha256").hexdigest() != digest:
                            raise ValueError("catalogue_cache_missing_or_changed")
                verified[str(local)] = entry
        write_json(
            self.directory / VERIFIED_INDEX,
            {
                "version": 1,
                "full_at": now if index is None else index["full_at"],
                "files": verified,
            },
        )
        return True

    def recover_local_publications(self):
        """Complete interrupted receipts from existing parsed bytes, without HTTP.

        Called before any new workers while the CLI owns the collection lock.
        Interrupted temporary media are not successful immutable file artifacts.
        """
        for path in (self.directory / "files").glob(".partial-*"):
            token = path.name[len(".partial-") :]
            if (
                len(token) == 32
                and all(character in "0123456789abcdef" for character in token)
                and not path.is_symlink()
                and path.is_file()
            ):
                if self.stopped():
                    return
                path.unlink()
        rows = self.queue.db.execute(
            "SELECT t.id,t.url,r.fetched_at,g.gig_id FROM tasks t "
            "JOIN responses r ON r.task_id=t.id "
            "JOIN details.gigs g ON g.observation_id=? || t.id "
            "WHERE t.status='done' AND t.kind='detail' ORDER BY t.id",
            (self.prefix,),
        )
        for task_id, url, fetched_at, gig_id in rows:
            if self.stopped():
                return
            hint = {
                "url": url,
                "observed_at": datetime.fromtimestamp(fetched_at, timezone.utc).isoformat(),
                "acquisition_id": self.prefix + str(task_id),
                "gig_id": gig_id,
            }
            if artifact_path(self.directory / "saved/gig.json", hint, "saved").is_file():
                continue
            parsed = artifact_path(self.directory / "parsed/gig.json", hint, "parsed")
            if not parsed.is_file():
                raise ValueError("catalogue_receipt_source_missing")
            value = read_json(parsed)
            gigs = value.get("tables", {}).get("gigs", [])
            if (
                any(value.get(key) != hint[key] for key in ("acquisition_id", "url", "observed_at"))
                or len(gigs) != 1
                or str(gigs[0].get("gig_id")) != str(gig_id)
            ):
                raise ValueError("catalogue_receipt_source_mismatch")
            save_gig(
                parsed,
                self.directory / "saved/gig.json",
                self.database,
                source_id=self.source_id,
                run_id=self.config["id"],
                context={"queue_task_id": task_id, "queue_database": "queue.sqlite"},
            )

    def run_id(self, url):
        previous = self.queue.db.execute("SELECT id FROM runs WHERE source=?", (url,)).fetchone()
        return previous[0] if previous else self.queue.start(parser.NAME, url)

    def bootstrap(self):
        """Keep the actual directory response, then give each category an isolated queue."""
        if self.global_error():
            return False
        if self.campaign_plan is not None:
            for url in self.category_urls:
                self.run_id(url)
            return True
        run_id = self.run_id(DIRECTORY)
        while not self.stopped():
            self.recover_transient_tasks()
            if self.global_error():
                return False
            done = self.queue.db.execute(
                "SELECT body FROM responses JOIN tasks ON tasks.id=responses.task_id "
                "WHERE run_id=? AND tasks.status='done' AND tasks.url=?",
                (run_id, DIRECTORY),
            ).fetchone()
            if done is not None:
                break
            task = self.queue.db.execute(
                "SELECT status,ready_at,lease_until FROM tasks WHERE run_id=? AND url=?",
                (run_id, DIRECTORY),
            ).fetchone()
            if task[0] not in ("pending", "running"):
                return False
            ready_at = task[2] if task[0] == "running" else task[1]
            if ready_at is not None and ready_at > time.time():
                if not self.wait_for_retry(ready_at - time.time()):
                    return False
                continue
            transport = self.transport_factory()
            try:
                collect(
                    self.queue,
                    parser,
                    transport,
                    source_url=DIRECTORY,
                    run_id=run_id,
                    max_requests=1,
                    pause=0,
                    followup_policy=lambda page, task: [],
                    stop_requested=self.stopped,
                )
            finally:
                transport.close()
            self.recover_transient_tasks()
        else:
            return False
        page = parser.parse(done[0], DIRECTORY)
        for request in page.followups:
            self.run_id(request.url)
        return True

    def followups(self, page, task):
        """Share detail captures across categories while preserving every listing observation."""
        selected = []
        gig_ids = {record.url: record.id for record in page.records if record.kind == "gig"}
        for request in page.followups:
            if (
                request.kind == "detail"
                and existing_detail_task(self.queue.db, request.url, gig_ids.get(request.url))
                is not None
            ):
                continue
            selected.append(request)
        return selected

    def eligible_runs(self):
        if self.scope is not None:
            return self.scope.run_ids()
        return [
            row[0]
            for row in self.queue.db.execute(
                "SELECT r.id FROM runs r WHERE r.source!=? "
                "AND EXISTS(SELECT 1 FROM tasks t WHERE t.run_id=r.id "
                "AND t.status IN ('pending','running')) "
                "ORDER BY r.rowid",
                (DIRECTORY,),
            )
        ]

    def _quarantined_task_ids(self):
        """Match operator-pinned historical errors without mutating or replaying them."""
        configured = self.config.get("quarantined_tasks")
        if configured is None:
            return set(), True
        if not isinstance(configured, list):
            return set(), False
        fields = {"id", "run_id", "status", "error", "attempts"}
        ids = set()
        for pin in configured:
            if (
                not isinstance(pin, dict)
                or set(pin) != fields
                or type(pin["id"]) is not int
                or pin["id"] <= 0
                or not isinstance(pin["run_id"], str)
                or not pin["run_id"]
                or pin["status"] not in ("blocked", "failed")
                or not isinstance(pin["error"], str)
                or type(pin["attempts"]) is not int
                or pin["attempts"] < 0
            ):
                return set(), False
            row = self.queue.db.execute(
                "SELECT id,run_id,status,error,attempts FROM tasks WHERE id=?",
                (pin["id"],),
            ).fetchone()
            if row is None or dict(row) != pin:
                return set(), False
            ids.add(pin["id"])
        return ids, True

    def global_error(self):
        """Keep independent work admissible after an explicitly unresolved solver attempt."""
        quarantined, valid = self._quarantined_task_ids()
        if not valid:
            return True
        admissible = (
            "Solver failed: SolverError: impulse_task_terminal_failure",
            *SAFE_ADMISSION_RETRIES,
            # This attempted submission stays blocked; it is not a no-submit retry.
            UNRESOLVED_SOLVER_ATTEMPT,
        )
        rows = self.queue.db.execute(
            "SELECT id FROM tasks WHERE status IN ('blocked','failed') "
            "AND (error='Hub lease acquisition outcome unknown' "
            "OR (error LIKE 'Solver failed:%' "
            "AND error NOT IN (" + ",".join("?" for _ in admissible) + ")) "
            "OR error LIKE '%SolverUnsettled%')",
            admissible,
        ).fetchall()
        return any(row[0] not in quarantined for row in rows)

    def project_details(self, limit=256):
        """Project already committed HTTP captures without a second request or changed IDs."""
        scoped = (
            "AND t.id IN (SELECT task_id FROM fiverr_category_scope_tasks WHERE scope_id=?) "
            if self.scope is not None
            else ""
        )
        rows = self.queue.db.execute(
            "SELECT t.id,t.url,r.body,r.fetched_at,r.status_code FROM tasks t "
            "JOIN responses r ON r.task_id=t.id WHERE t.kind='detail' AND t.status='done' "
            "AND EXISTS(SELECT 1 FROM observations page WHERE page.task_id=t.id AND page.kind='gig') "
            "AND NOT EXISTS(SELECT 1 FROM details.observations o "
            "WHERE o.observation_id=? || t.id) " + scoped + "ORDER BY t.id LIMIT ?",
            (self.prefix, *((self.scope.scope_id,) if self.scope is not None else ()), limit),
        ).fetchall()
        for row in rows:
            raw = {
                "schema_version": VERSION,
                "kind": RAW,
                "ok": True,
                "acquisition_id": self.prefix + str(row[0]),
                "url": row[1],
                "observed_at": datetime.fromtimestamp(row[3], timezone.utc).isoformat(),
                "provider": "hub",
                "payload": parser.extract_json(row[2], row[1]),
                "transport": {"http_status": row[4]},
            }
            raw_path = save_artifact(self.directory / "raw/gig.json", raw, "raw")
            parsed = parser.parse_gig(raw_path, self.directory / "parsed/gig.json")
            save_gig(
                parsed,
                self.directory / "saved/gig.json",
                self.database,
                source_id=self.source_id,
                run_id=self.config["id"],
                context={"queue_task_id": row[0], "queue_database": "queue.sqlite"},
            )
        return len(rows)

    def project_resources(self, limit=256):
        scoped = (
            "AND t.id IN (SELECT task_id FROM fiverr_category_scope_tasks WHERE scope_id=?) "
            if self.scope is not None
            else ""
        )
        rows = self.queue.db.execute(
            "SELECT t.id,t.url,r.fetched_at,p.record_id,p.data_json FROM tasks t "
            "JOIN responses r ON r.task_id=t.id JOIN observations p ON p.task_id=t.id "
            "WHERE t.status='done' AND p.kind='portfolio_project' AND NOT EXISTS("
            "SELECT 1 FROM details.observations o WHERE o.observation_id=? || t.id || ':' || p.record_id) "
            + scoped
            + "ORDER BY t.id LIMIT ?",
            (
                self.prefix + "resource:",
                *((self.scope.scope_id,) if self.scope is not None else ()),
                limit,
            ),
        ).fetchall()
        with observations.connection(self.database) as db, db:
            for row in rows:
                fiverr_resources.put_project(
                    db,
                    json.loads(row[4]),
                    source_id=self.source_id,
                    run_id=self.config["id"],
                    acquisition_id=self.prefix + "resource:" + str(row[0]) + ":" + row[3],
                    observed_at=datetime.fromtimestamp(row[2], timezone.utc).isoformat(),
                    url=row[1],
                    context={"queue_task_id": row[0], "queue_record_id": row[3]},
                )
        return len(rows)

    def media_candidates(self, limit, namespace="gig"):
        """Return a bounded set; a successful URL cannot starve later pending files."""
        links, events = {
            "gig": ("media_links", "download_events"),
            "portfolio": ("portfolio_media_links", "portfolio_download_events"),
        }[namespace]
        self.media_retry_at[namespace] = None
        result = []
        scoped = ""
        scope_params = ()
        if self.scope is not None:
            allowed = self.scope.observation_ids()
            if not allowed:
                return []
            scoped = "AND l.observation_id IN (SELECT value FROM json_each(?)) "
            scope_params = (json.dumps(allowed),)
        with observations.connection(self.database) as db:
            isolated = quarantined_urls(db)
            rows = db.execute(
                f"SELECT l.url,MIN(l.observation_id) FROM {links} l "
                f"WHERE l.requires_resolution=0 AND NOT EXISTS(SELECT 1 FROM {events} d "
                "WHERE d.media_link_id=l.row_id AND d.status IN (?,?,?)) "
                + scoped
                + "GROUP BY l.url ORDER BY MIN(l.rowid)",
                (*SUCCESS, *scope_params),
            )
            for url, observation_id in rows:
                if url in isolated:
                    continue
                history = db.execute(
                    f"SELECT d.error,d.http_status,d.finished_at,d.status FROM {events} d "
                    f"JOIN {links} l ON l.row_id=d.media_link_id WHERE l.url=? "
                    "GROUP BY d.started_at,d.finished_at,d.error,d.http_status,d.status "
                    "ORDER BY MAX(d.rowid)",
                    (url,),
                ).fetchall()
                # Existing bytes can still attach missing references without a new GET.
                if not any(event[3] in SUCCESS for event in history):
                    failures = [
                        event
                        for event in history
                        if event[3] == "failed" and event[0] != "hub_maintenance"
                    ]
                    temporary = [
                        event for event in failures if transient_network_error(event[0], event[1])
                    ]
                    if len(failures) - len(temporary) >= 3:
                        continue
                    if failures and transient_network_error(failures[-1][0], failures[-1][1]):
                        ready_at = datetime.fromisoformat(
                            failures[-1][2]
                        ).timestamp() + media_retry_delay(len(temporary))
                        if ready_at > time.time():
                            current = self.media_retry_at[namespace]
                            self.media_retry_at[namespace] = (
                                ready_at if current is None else min(current, ready_at)
                            )
                            continue
                result.append((url, observation_id))
                if len(result) >= limit:
                    break
        return result

    def download_media(
        self, *, workers=4, limit=32, max_bytes=512 * 1024 * 1024, requester=None, namespace="gig"
    ):
        candidates = self.media_candidates(limit, namespace)
        if not candidates:
            return None
        leases = None
        if requester is None:
            leases = MediaLeases(max_bytes)
            requester = leases.get
        try:
            return self._download_media(
                candidates, requester, max_bytes=max_bytes, workers=workers, namespace=namespace
            )
        finally:
            if leases is not None:
                leases.close()

    def _download_media(self, candidates, requester, *, max_bytes, workers, namespace):
        if self.stop_on_protection:
            get_media = requester

            def requester(url, **options):
                response = get_media(url, **options)
                failure = getattr(response, "parser_failure", None) or {}
                if failure.get("blocked") or response.status_code in (401, 403, 429):
                    self.protection_stop(response.status_code)
                return response

        return download(
            self.database,
            list(dict.fromkeys(row[1] for row in candidates)),
            self.directory / "files",
            max_files=len(candidates),
            max_bytes=max_bytes,
            workers=workers,
            all_variants=True,
            reuse_existing=True,
            urls=[row[0] for row in candidates],
            include_avatars=True,
            namespace=namespace,
            stop_requested=self.stopped,
            requester=requester,
        )

    def snapshot(self, status, **extra):
        if self.rankings is not None:
            self.rankings.sync()
            write_json(self.directory / "campaign-report.json", self.rankings.report())
        extra.setdefault("requests_this_invocation", self.requests_this_invocation)
        extra.setdefault("route_selection", CaptchaOnlyHubClient.last_decision)
        tasks = {
            row[0]: row[1]
            for row in self.queue.db.execute("SELECT status,COUNT(*) FROM tasks GROUP BY status")
        }
        categories = self.queue.db.execute(
            "SELECT COUNT(*) FROM runs WHERE source!=?", (DIRECTORY,)
        ).fetchone()[0]
        categories_started = self.queue.db.execute(
            "SELECT COUNT(*) FROM runs r WHERE r.source!=? AND EXISTS("
            "SELECT 1 FROM tasks t WHERE t.run_id=r.id AND t.attempts>0)",
            (DIRECTORY,),
        ).fetchone()[0]
        unique_gigs = self.queue.db.execute(
            "SELECT COUNT(*) FROM records WHERE platform='fiverr' AND kind='gig'"
        ).fetchone()[0]
        with observations.connection(self.database) as db:
            rich_gigs = db.execute("SELECT COUNT(*) FROM gigs").fetchone()[0]
            projects = db.execute(
                "SELECT COUNT(DISTINCT username || char(0) || project_id) FROM portfolio_projects "
                "WHERE content_complete=1"
            ).fetchone()[0]
            files, size = db.execute(
                "SELECT COUNT(*),COALESCE(SUM(byte_size),0) FROM ("
                "SELECT file_sha256,MAX(byte_size) AS byte_size FROM ("
                "SELECT * FROM download_events UNION ALL SELECT * FROM portfolio_download_events) "
                "WHERE status IN (?,?,?) GROUP BY file_sha256)",
                SUCCESS,
            ).fetchone()
            unresolved = db.execute(
                "SELECT COUNT(*) FROM (SELECT requires_resolution FROM media_links UNION ALL "
                "SELECT requires_resolution FROM portfolio_media_links) WHERE requires_resolution!=0"
            ).fetchone()[0]
            failed_files = db.execute(
                "WITH events AS (SELECT * FROM download_events UNION ALL SELECT * FROM portfolio_download_events) "
                "SELECT COUNT(DISTINCT media_link_id) FROM events d WHERE status='failed' "
                "AND NOT EXISTS(SELECT 1 FROM events ok WHERE ok.media_link_id=d.media_link_id "
                "AND ok.status IN (?,?,?))",
                SUCCESS,
            ).fetchone()[0]
        result = dict(
            status=status,
            updated_at=datetime.now(timezone.utc).isoformat(),
            categories=categories,
            categories_started=categories_started,
            unique_gigs=unique_gigs,
            saved_gigs=rich_gigs,
            portfolio_projects=projects,
            media_files=files,
            media_bytes=size,
            unresolved_media=unresolved,
            failed_media=failed_files,
            tasks=tasks,
            full_catalogue_complete=False,
            all_reviews=False,
            all_seller_projects=False,
            **extra,
        )
        write_json(
            self.directory / "checkpoint.json", {**result, "source_cursor": self.source_cursor}
        )
        observation = telemetry.CURRENT.get()
        if observation is not None:
            observation.snapshot(**result, role="catalogue", operation="catalogue_crawl")
        return result

    def run(
        self,
        *,
        workers=8,
        media_workers=4,
        batch_requests=64,
        max_requests=None,
        pause=0.5,
        min_free_bytes=10 * 1024**3,
        media_requester=None,
    ):
        if self.stopped():
            return self.snapshot("stopped", stop_reason="stop_file")
        try:
            self.recover_local_publications()
            if not self.verify_files():
                return self.snapshot("stopped", stop_reason="stop_file")
        except ValueError:
            return self.snapshot("blocked", stop_reason="cache_missing_or_changed")
        self.recover_transient_tasks()
        if self.global_error():
            return self.snapshot("blocked", stop_reason="uncertain_acquisition_or_solver")
        if not self.bootstrap():
            if self.stopped():
                return self.snapshot("stopped", stop_reason="stop_file")
            if self.global_error():
                return self.snapshot("blocked", stop_reason="uncertain_acquisition_or_solver")
            return self.snapshot("blocked", stop_reason="directory_unavailable")
        if self.category_urls is not None:
            try:
                self.scope = CategoryScope(self.queue, self.category_urls, self.config["id"])
                self.queue.scope = self.scope
                self.scope.sync()
                self.recover_transient_tasks()
            except ValueError:
                return self.snapshot("blocked", stop_reason="category_scope_unavailable")
        processed = 0
        while not self.stopped():
            if shutil.disk_usage(self.directory).free < min_free_bytes:
                return self.snapshot("paused", stop_reason="disk_space")
            if self.scope is not None:
                self.scope.sync()
                self.recover_transient_tasks()
            self.project_details()
            self.project_resources()
            if self.global_error():
                return self.snapshot("blocked", stop_reason="uncertain_acquisition_or_solver")
            media_deferred = False
            media_progress = False
            media_limit = min(32, batch_requests)
            media_result = self.download_media(
                workers=media_workers, requester=media_requester, limit=media_limit
            )
            if self.global_error():
                return self.snapshot("blocked", stop_reason="uncertain_acquisition_or_solver")
            if self.stopped():
                break
            media_progress = bool(
                media_result
                and any(event.get("status") in SUCCESS for event in media_result["events"])
            )
            if media_result and any(
                event.get("error") == "hub_maintenance" for event in media_result["events"]
            ):
                media_deferred = True
            media_result = self.download_media(
                workers=media_workers,
                requester=media_requester,
                namespace="portfolio",
                limit=media_limit,
            )
            if self.global_error():
                return self.snapshot("blocked", stop_reason="uncertain_acquisition_or_solver")
            if self.stopped():
                break
            media_progress = media_progress or bool(
                media_result
                and any(event.get("status") in SUCCESS for event in media_result["events"])
            )
            if media_result and any(
                event.get("error") == "hub_maintenance" for event in media_result["events"]
            ):
                media_deferred = True
            runs = self.eligible_runs()
            remaining = None if max_requests is None else max_requests - processed
            if remaining is not None and remaining <= 0:
                return self.snapshot("paused", stop_reason="request_budget")
            if not runs:
                if media_deferred:
                    wait_for_maintenance(self.stopped)
                    continue
                if (
                    self.media_candidates(1)
                    or self.media_candidates(1, "portfolio")
                    or self.project_details()
                    or self.project_resources()
                ):
                    continue
                deadlines = [value for value in self.media_retry_at.values() if value is not None]
                if deadlines:
                    self.snapshot("running", stop_reason="network_retry")
                    if not self.wait_for_retry(min(deadlines) - time.time()):
                        break
                    continue
                scoped = (
                    "AND id IN (SELECT task_id FROM fiverr_category_scope_tasks WHERE scope_id=?) "
                    if self.scope is not None
                    else ""
                )
                terminal = self.queue.db.execute(
                    "SELECT 1 FROM tasks WHERE status IN ('failed','blocked') "
                    + scoped
                    + "LIMIT 1",
                    (self.scope.scope_id,) if self.scope is not None else (),
                ).fetchone()
                return self.snapshot(
                    "partial" if terminal else "frontier_exhausted",
                    stop_reason="partition_errors" if terminal else "observed_frontier_exhausted",
                )
            if self.scope is not None and not self.scope.ready():
                # A long safe solver cooldown must not hold the page executor or
                # prevent remaining authorized media from being saved.
                if media_progress:
                    continue
                deadlines = [value for value in self.media_retry_at.values() if value is not None]
                next_page = self.scope.next_ready_at()
                if next_page is not None:
                    deadlines.append(next_page)
                self.snapshot("running", stop_reason="network_retry")
                if not self.wait_for_retry(min(deadlines) - time.time() if deadlines else 5):
                    break
                continue
            budget = batch_requests if remaining is None else min(batch_requests, remaining)
            offset = self.source_cursor % len(runs)
            runs = runs[offset:] + runs[:offset]
            self.snapshot("running", requests_this_invocation=processed)
            try:
                result = execute_queue(
                    self.queue,
                    self.adapter,
                    runs,
                    workers=workers,
                    transport_factory=self.transport_factory,
                    max_requests=budget,
                    pause=pause,
                    phase="interleaved",
                    followup_policy=self.followups,
                    after_task=self.after_task,
                    stop_requested=lambda: self.stopped()
                    or self.global_error()
                    or (self.scope is not None and not self.scope.ready()),
                    continue_on_error=True,
                    on_maintenance=self.report_maintenance,
                )
            except Exception:
                # Workers have drained before execute_queue raises. Preserve
                # their committed captures and replace the stale running state.
                try:
                    self.project_details()
                    self.project_resources()
                finally:
                    self.snapshot("blocked", stop_reason="worker_error")
                raise
            processed += result["requests_this_invocation"]
            self.requests_this_invocation = processed
            self.source_cursor += max(1, result["requests_this_invocation"])
            self.snapshot("running", requests_this_invocation=processed)
            if result["requests_this_invocation"] == 0:
                if not self.wait_for_retry(1):
                    break
        self.project_details()
        self.project_resources()
        return self.snapshot("stopped", stop_reason="stop_file")

    def protection_stop(self, status, task_id=None):
        try:
            with (self.directory / "stop.requested").open("x", encoding="utf-8") as out:
                json.dump(
                    {
                        "operation": "campaign_access_stop",
                        "http_status": status,
                        "task_id": task_id,
                    },
                    out,
                )
        except FileExistsError:
            pass

    def after_task(self, task, kind):
        if self.stop_on_protection:
            result = self.queue.db.execute(
                "SELECT t.status,r.status_code,t.error FROM tasks t "
                "LEFT JOIN responses r ON r.task_id=t.id WHERE t.id=?",
                (task["id"],),
            ).fetchone()
            if result[0] == "blocked" or result[1] in (401, 403, 429) or result[2] == "HTTP 429":
                self.protection_stop(result[1], task["id"])
                return
        self.recover_transient_tasks(task["id"])
        if self.scope is not None:
            self.scope.sync()


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--directory", type=Path, required=True)
    cli.add_argument("--workers", type=int, default=8)
    cli.add_argument("--media-workers", type=int, default=4)
    cli.add_argument("--batch-requests", type=int, default=64)
    cli.add_argument("--max-requests", type=int)
    cli.add_argument("--pause", type=float, default=0.5)
    cli.add_argument("--min-free-gib", type=float, default=10)
    cli.add_argument("--solve-challenges", action="store_true")
    cli.add_argument("--category", action="append")
    cli.add_argument("--campaign", type=Path)
    args = cli.parse_args(argv)
    try:
        args.category = validate_categories(args.category)
        plan = validate_plan(read_json(args.campaign)) if args.campaign is not None else None
        if plan is not None and args.category is not None:
            raise ValueError("campaign_and_category_are_exclusive")
    except (OSError, ValueError) as error:
        cli.error(str(error))
    if (
        not 1 <= args.workers <= 64
        or not 1 <= args.media_workers <= 256
        or args.batch_requests < 1
        or args.max_requests is not None
        and args.max_requests < 1
        or args.pause < 0
        or args.min_free_gib < 1
    ):
        cli.error("invalid collection limits")

    def make_transport():
        return catalogue_transport(solve_challenges=args.solve_challenges)

    with run_lock(args.directory / ".owner"):
        with telemetry.observe("fiverr", "fl_parsing.fiverr.catalogue"):
            catalogue = Catalogue(
                args.directory,
                transport_factory=make_transport,
                category_urls=args.category,
                campaign_plan=plan,
                stop_on_protection=plan is not None and not args.solve_challenges,
            )
            try:
                result = catalogue.run(
                    workers=args.workers,
                    media_workers=args.media_workers,
                    batch_requests=args.batch_requests,
                    max_requests=args.max_requests,
                    pause=args.pause,
                    min_free_bytes=int(args.min_free_gib * 1024**3),
                )
                print(json.dumps(result, ensure_ascii=False), flush=True)
                return 0 if result["status"] in ("stopped", "frontier_exhausted", "paused") else 2
            finally:
                catalogue.close()


if __name__ == "__main__":
    raise SystemExit(main())
