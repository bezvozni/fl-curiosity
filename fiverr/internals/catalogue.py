"""Resume a public Fiverr catalogue crawl and download its observed media through Hub."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import threading
import time
import traceback
import uuid

from requests import Response

from ... import telemetry
from ...artifacts import read_json, run_lock, write_json
from ...paths import FIVERR_CATALOGUE_DB, FIVERR_DATA, FIVERR_V7_DB
from ...parallel import execute_queue
from ...runner import collect, wait_for_maintenance
from ...network import get as hub_get
from ...transport import HTTPFailure, HubTransport
from . import gig
from ..db import observations
from .. import parser
from ..db import resources
from .campaign import category_urls as campaign_urls, validate_plan
from .catalogue_transport import (
    MediaLeases,
    catalogue_transport,
    media_retry_delay,
    retry_delay,
    transient_network_error,
)
from ..contracts import RAW, VERSION, artifact_path, save_artifact
from ..db.gig_writer import save_gig
from .media import ALLOWED_HOSTS, download, quarantined_urls
from ..db.producer_registry import register_parser
from .scope import CategoryScope, ScopedStore, existing_detail_task, validate_categories
from .rankings import CampaignParser, RankingStore
from .. import replay as v7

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
# An unsolved CAPTCHA or an unknown lease/solver outcome no longer stops the collection
# (Ars, 2026-12-05): the task and all it left behind go to incidents/ and every other page
# goes on. The task itself stays blocked, so a paid submission of unknown outcome is not
# repeated on its own; only the directory, without which nothing can be walked, is retried.
DIRECTORY_RETRY_MAX_SECONDS = 24 * 3600
INCIDENTS = "incidents"
MEDIA_EVERY = 4


def unresolved(error):
    """Errors that used to stop the whole collection: unknown lease or solver outcomes."""
    return isinstance(error, str) and (
        error == "Hub lease acquisition outcome unknown"
        or error.startswith("Solver failed:")
        or "SolverUnsettled" in error
        or error == "Browser challenge"
    )


def catalogue_database(directory):
    """The production collection keeps its results in the earnings root; others locally."""
    if Path(directory).resolve() == (FIVERR_DATA / "catalogue").resolve():
        return FIVERR_CATALOGUE_DB
    return Path(directory) / "observations.sqlite"


def v7_database(directory):
    """Where the catalogue projects its pages into the v7 database (keyed by Fiverr's ids)."""
    if Path(directory).resolve() == (FIVERR_DATA / "catalogue").resolve():
        return FIVERR_V7_DB
    return Path(directory) / "fiverr-v7.sqlite"


class Catalogue:
    """Own only this collection's queue, projections, files and checkpoint."""

    def __init__(
        self,
        directory,
        *,
        transport_factory=None,
        category_urls=None,
        campaign_plan=None,
    ):
        self.campaign_plan = validate_plan(campaign_plan) if campaign_plan is not None else None
        if self.campaign_plan is not None:
            if category_urls is not None:
                raise ValueError("campaign_and_category_are_exclusive")
            category_urls = campaign_urls(self.campaign_plan)
        self.category_urls = validate_categories(category_urls)
        self.scope = None
        self.directory = Path(directory).resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.database = catalogue_database(self.directory)
        manifest = self.directory / "collection.json"
        if not manifest.exists():
            if self.database.exists() or any(
                (self.directory / name).exists()
                for name in (
                    "queue.sqlite",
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
        existing = self.database
        if existing.exists():
            with closing(sqlite3.connect(existing.as_uri() + "?mode=ro", uri=True)) as db:
                previous = db.execute(
                    "SELECT run_id FROM collection_runs WHERE kind='catalogue'"
                ).fetchall()
                if previous and previous != [(self.config["id"],)]:
                    raise ValueError("catalogue_manifest_identity_mismatch")
        # Detail bodies are not kept (Ars, 2026-12-05): each page is saved to v7 and v6 while
        # it is in memory (page_fetched), a failed page's body goes to incidents/.
        self.queue = ScopedStore(self.directory / "queue.sqlite")
        self.queue.on_finish = self.page_fetched
        self.queue.on_fail = self.failed_body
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
                "CREATE TABLE IF NOT EXISTS catalogue_incidents("
                "task_id INTEGER NOT NULL,attempts INTEGER NOT NULL,error TEXT NOT NULL,"
                "recorded_at REAL NOT NULL,PRIMARY KEY(task_id,attempts,error))"
            )
            self.queue.db.execute(
                "CREATE TABLE IF NOT EXISTS catalogue_network_retries("
                "task_id INTEGER PRIMARY KEY REFERENCES tasks(id),"
                "attempts INTEGER NOT NULL,ready_at REAL NOT NULL)"
            )
        observations.initialize(self.database)
        self.queue.db.execute("ATTACH DATABASE ? AS details", (str(self.database),))
        with observations.connection(self.database) as db, db:
            resources.initialize(db)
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
        self.v7_database = v7_database(self.directory)
        self.v7 = {}
        self.v7_prepared = False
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

    def record_incident(self, task_id):
        """Save what a failed task left for agents and the developer; once per attempt.

        incidents/<task id>-<attempt>.json holds the task, its last response metadata, its
        retry state and the time; the response body, if any, sits next to it as .body.
        A failed write never stops the collection.
        """
        task = self.queue.db.execute(
            "SELECT t.*,r.source AS run_source FROM tasks t LEFT JOIN runs r ON r.id=t.run_id "
            "WHERE t.id=?",
            (task_id,),
        ).fetchone()
        if task is None or not task["error"]:
            return False
        known = self.queue.db.execute(
            "SELECT 1 FROM catalogue_incidents WHERE task_id=? AND attempts=? AND error=?",
            (task_id, task["attempts"], task["error"]),
        ).fetchone()
        if known is not None:
            return False
        response = self.queue.db.execute(
            "SELECT fetched_at,status_code,sha256,body FROM responses WHERE task_id=?",
            (task_id,),
        ).fetchone()
        retry = self.queue.db.execute(
            "SELECT attempts,ready_at FROM catalogue_network_retries WHERE task_id=?", (task_id,)
        ).fetchone()
        name = f"{task_id}-{task['attempts']}"
        folder = self.directory / INCIDENTS
        body = response[3] if response is not None else None
        kept = (folder / (name + ".body.gz")).exists()
        record = {
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "task": {key: task[key] for key in task.keys()},
            "response": (
                {
                    "fetched_at": response[0],
                    "status_code": response[1],
                    "sha256": response[2],
                    "bytes": len(body) if body else None,
                    "body_file": name + ".body.gz" if body or kept else None,
                }
                if response is not None
                else None
            ),
            "previous_retry": {"attempts": retry[0], "ready_at": retry[1]} if retry else None,
            "collection": self.config["id"],
        }
        try:
            folder.mkdir(exist_ok=True)
            if body and not kept:
                (folder / (name + ".body.gz")).write_bytes(gzip.compress(body))
            write_json(folder / (name + ".json"), record)
        except OSError:
            return False
        with self.queue.db:
            self.queue.db.execute(
                "INSERT OR IGNORE INTO catalogue_incidents VALUES(?,?,?,?)",
                (task_id, task["attempts"], task["error"], time.time()),
            )
        return True

    def record_incidents(self):
        """Record every unresolved task not yet saved; the collection goes on either way."""
        rows = self.queue.db.execute(
            "SELECT id,status,error FROM tasks WHERE status IN ('blocked','failed') "
            "AND error IS NOT NULL AND id NOT IN (SELECT task_id FROM catalogue_incidents) "
            "ORDER BY id LIMIT 1000"
        ).fetchall()
        return sum(
            self.record_incident(row[0])
            for row in rows
            if row[1] == "blocked" or unresolved(row[2])
        )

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
        self.record_incidents()
        if self.campaign_plan is not None:
            for url in self.category_urls:
                self.run_id(url)
            return True
        run_id = self.run_id(DIRECTORY)
        while not self.stopped():
            self.recover_transient_tasks()
            self.record_incidents()
            done = self.queue.db.execute(
                "SELECT body FROM responses JOIN tasks ON tasks.id=responses.task_id "
                "WHERE run_id=? AND tasks.status='done' AND tasks.url=?",
                (run_id, DIRECTORY),
            ).fetchone()
            if done is not None:
                break
            task = self.queue.db.execute(
                "SELECT status,ready_at,id,attempts FROM tasks WHERE run_id=? AND url=?",
                (run_id, DIRECTORY),
            ).fetchone()
            if task[0] not in ("pending", "running"):
                # Without the directory there is nothing to walk: keep the evidence and try
                # it again later instead of ending the collection.
                self.record_incident(task[2])
                with self.queue.db:
                    self.queue.db.execute(
                        "UPDATE tasks SET status='pending',ready_at=? WHERE id=? AND owner IS NULL",
                        (
                            time.time()
                            + min(DIRECTORY_RETRY_MAX_SECONDS, retry_delay(task[3]) * 6),
                            task[2],
                        ),
                    )
                continue
            # A running mark left by a killed run is cleared by collect() before it claims.
            if task[0] == "pending" and task[1] > time.time():
                if not self.wait_for_retry(task[1] - time.time()):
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
            "AND length(r.body)>0 "
            "AND EXISTS(SELECT 1 FROM observations page WHERE page.task_id=t.id AND page.kind='gig') "
            "AND NOT EXISTS(SELECT 1 FROM details.observations o "
            "WHERE o.observation_id=? || t.id) " + scoped + "ORDER BY t.id LIMIT ?",
            (self.prefix, *((self.scope.scope_id,) if self.scope is not None else ()), limit),
        ).fetchall()
        for row in rows:
            self.project_detail(*row)
        return len(rows)

    def project_detail(self, task_id, url, body, fetched_at, status_code):
        """Write one fetched gig page through the v6 file chain into the v6 database."""
        raw = {
            "schema_version": VERSION,
            "kind": RAW,
            "ok": True,
            "acquisition_id": self.prefix + str(task_id),
            "url": url,
            "observed_at": datetime.fromtimestamp(fetched_at, timezone.utc).isoformat(),
            "provider": "hub",
            "payload": parser.extract_json(body, url),
            "transport": {"http_status": status_code},
        }
        raw_path = save_artifact(self.directory / "raw/gig.json", raw, "raw")
        parsed = gig.parse_gig(raw_path, self.directory / "parsed/gig.json")
        save_gig(
            parsed,
            self.directory / "saved/gig.json",
            self.database,
            source_id=self.source_id,
            run_id=self.config["id"],
            context={"queue_task_id": task_id, "queue_database": "queue.sqlite"},
        )

    def page_fetched(self, task, page, body, status_code):
        """Save a finished page to v7 and, for a gig, to v6 while its body is in memory.

        A page that does not parse or save keeps its body in incidents/ for the parser fix;
        the collection goes on either way.
        """
        # The same time the queue recorded, so v6 receipts and v7 rows name one observation.
        row = self.queue.db.execute(
            "SELECT fetched_at FROM responses WHERE task_id=?", (task["id"],)
        ).fetchone()
        fetched = row[0] if row is not None else time.time()
        try:
            if not self.v7_prepared:
                v7.prepare(self.v7_database)
                self.v7_prepared = True
            entity, outcome, error = v7.save_fetched(
                self.v7_database,
                v7.archive_name(self.directory / "queue.sqlite"),
                task["id"],
                task["url"],
                task["kind"],
                body,
                datetime.fromtimestamp(fetched, timezone.utc).isoformat(),
            )
        except Exception as failure:
            entity, outcome, error = None, "failed", type(failure).__name__ + ": " + str(failure)
            self.v7 = {**self.v7, "v7_error": error[:200]}
        if entity is not None:
            totals = self.v7.get("v7_pages", {})
            key = outcome + ":" + entity
            totals[key] = totals.get(key, 0) + 1
            self.v7 = {**self.v7, "v7_pages": totals}
        if error:
            errors = self.v7.get("v7_last_errors", [])
            errors = [*errors, {"task_id": task["id"], "url": task["url"], "error": error}][-5:]
            self.v7 = {**self.v7, "v7_last_errors": errors}
            self.keep_body(task["id"], body, "v7: " + error)
        if task["kind"] == "detail" and any(record.kind == "gig" for record in page.records):
            try:
                self.project_detail(task["id"], task["url"], body, fetched, status_code)
            except Exception as failure:
                self.keep_body(task["id"], body, "v6: " + type(failure).__name__)

    def failed_body(self, task, message, body, status_code):
        """The body of a failed task, which the queue no longer keeps, for its incident."""
        self.keep_body(task["id"], body, message)

    def keep_body(self, task_id, body, reason):
        row = self.queue.db.execute("SELECT attempts FROM tasks WHERE id=?", (task_id,)).fetchone()
        name = f"{task_id}-{row[0] if row else 0}"
        try:
            (self.directory / INCIDENTS).mkdir(exist_ok=True)
            (self.directory / INCIDENTS / (name + ".body.gz")).write_bytes(gzip.compress(body))
            if not (self.directory / INCIDENTS / (name + ".json")).exists():
                write_json(
                    self.directory / INCIDENTS / (name + ".json"),
                    {
                        "recorded_at": datetime.now(timezone.utc).isoformat(),
                        "task_id": task_id,
                        "reason": reason[:500],
                        "body_file": name + ".body.gz",
                        "collection": self.config["id"],
                    },
                )
        except OSError:
            pass

    def project_v7(self, limit=500):
        """Parse fetched pages not yet in v7 into it; v6 projections above stay as they are.

        A v7 failure does not stop the collection: it is reported in the checkpoint as
        v7_error, and the same pages are tried again on the next call.
        """
        try:
            result = v7.project(self.directory / "queue.sqlite", self.v7_database, limit=limit)
        except Exception as error:
            self.v7 = {**self.v7, "v7_error": type(error).__name__ + ": " + str(error)[:200]}
            return 0
        totals = self.v7.get("v7_pages", {})
        for outcome in ("saved", "failed"):
            for kind, count in result[outcome].items():
                key = outcome + ":" + kind
                totals[key] = totals.get(key, 0) + count
        self.v7 = {"v7_pages": totals, "v7_last_errors": result["errors"][:5]}
        return result["pages"]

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
                resources.put_project(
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
        get_media = requester

        def requester(url, **options):
            response = get_media(url, **options)
            failure = getattr(response, "parser_failure", None) or {}
            if failure.get("blocked") or response.status_code in (401, 403, 429):
                self.media_protection(url, response.status_code, failure)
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
        tasks = {
            row[0]: row[1]
            for row in self.queue.db.execute("SELECT status,COUNT(*) FROM tasks GROUP BY status")
        }
        extra = {**self.v7, **extra}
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
        if not self.bootstrap():
            return self.snapshot("stopped", stop_reason="stop_file")
        if self.category_urls is not None:
            try:
                self.scope = CategoryScope(self.queue, self.category_urls, self.config["id"])
                self.queue.scope = self.scope
                self.scope.sync()
                self.recover_transient_tasks()
            except ValueError:
                return self.snapshot("blocked", stop_reason="category_scope_unavailable")
        processed = 0
        worker_errors = 0
        cycle = 0
        while not self.stopped():
            if shutil.disk_usage(self.directory).free < min_free_bytes:
                return self.snapshot("paused", stop_reason="disk_space")
            if self.scope is not None:
                self.scope.sync()
                self.recover_transient_tasks()
            self.project_details()
            self.project_resources()
            self.project_v7()
            self.record_incidents()
            media_deferred = False
            media_progress = False
            # Pages first: gigs, sellers and reviews are the data; media only every
            # MEDIA_EVERY cycles while pages wait, and every cycle once they are done.
            cycle += 1
            pages_first = cycle % MEDIA_EVERY != 1 and bool(self.eligible_runs())
            media_limit = 0 if pages_first else min(32, batch_requests)
            media_result = self.download_media(
                workers=media_workers, requester=media_requester, limit=media_limit
            )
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
                    or (self.scope is not None and not self.scope.ready()),
                    continue_on_error=True,
                    on_maintenance=self.report_maintenance,
                )
            except Exception as exc:
                # Workers have drained before execute_queue raises. Preserve their
                # committed captures, keep the evidence and go on: a failed batch is
                # not a reason to stop (Ars, 2026-12-05). Expired claims return to
                # the queue by themselves.
                worker_errors += 1
                try:
                    self.project_details()
                    self.project_resources()
                finally:
                    self.worker_incident(exc, worker_errors)
                    self.snapshot("running", stop_reason="worker_error")
                if not self.wait_for_retry(min(300, 15 * 2 ** min(worker_errors, 5))):
                    break
                continue
            worker_errors = 0
            processed += result["requests_this_invocation"]
            self.requests_this_invocation = processed
            self.source_cursor += max(1, result["requests_this_invocation"])
            self.snapshot("running", requests_this_invocation=processed)
            if result["requests_this_invocation"] == 0:
                if not self.wait_for_retry(1):
                    break
        self.project_details()
        self.project_resources()
        self.project_v7()
        return self.snapshot("stopped", stop_reason="stop_file")

    def worker_incident(self, error, repeated):
        """A failed page batch: kept in incidents/ for debugging, never a stop."""
        name = "worker-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        try:
            (self.directory / INCIDENTS).mkdir(exist_ok=True)
            write_json(
                self.directory / INCIDENTS / (name + ".json"),
                {
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                    "error": type(error).__name__,
                    "message": str(error)[:2000],
                    "traceback": traceback.format_exception(error)[-20:],
                    "consecutive": repeated,
                    "collection": self.config["id"],
                },
            )
        except OSError:
            pass

    def media_protection(self, url, status, failure):
        """A protected media response: kept in incidents/ for debugging, never a stop."""
        name = "media-" + hashlib.sha256(f"{url}:{time.time()}".encode()).hexdigest()[:16]
        try:
            (self.directory / INCIDENTS).mkdir(exist_ok=True)
            write_json(
                self.directory / INCIDENTS / (name + ".json"),
                {
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                    "media_url": url,
                    "http_status": status,
                    "parser_failure": failure,
                    "collection": self.config["id"],
                },
            )
        except (OSError, TypeError, ValueError):
            pass

    def after_task(self, task, kind):
        result = self.queue.db.execute(
            "SELECT t.status,r.status_code,t.error FROM tasks t "
            "LEFT JOIN responses r ON r.task_id=t.id WHERE t.id=?",
            (task["id"],),
        ).fetchone()
        if result[0] == "blocked" or result[1] in (401, 403, 429) or result[2] == "HTTP 429":
            # Protection answers are evidence, not a reason to stop (Ars, 2026-12-05).
            self.record_incident(task["id"])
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
        return catalogue_transport(solve_challenges=args.solve_challenges, ledger=args.directory)

    def collect_once():
        catalogue = Catalogue(
            args.directory,
            transport_factory=make_transport,
            category_urls=args.category,
            campaign_plan=plan,
        )
        try:
            return catalogue.run(
                workers=args.workers,
                media_workers=args.media_workers,
                batch_requests=args.batch_requests,
                max_requests=args.max_requests,
                pause=args.pause,
                min_free_bytes=int(args.min_free_gib * 1024**3),
            )
        finally:
            catalogue.close()

    with run_lock(args.directory / ".owner"):
        with telemetry.observe("fiverr", "fl_curiosity.fiverr.catalogue"):
            result = keep_collecting(args.directory, collect_once, argv)
            print(json.dumps(result, ensure_ascii=False), flush=True)
            return 0 if result["status"] in ("stopped", "frontier_exhausted", "paused") else 2


RESTART_MAX_SECONDS = 900


def keep_collecting(directory, collect_once, argv=None, sleep=time.sleep):
    """Run the collection until it ends on purpose; any failure is a report and a restart.

    Ars, 2026-12-06: whatever goes wrong, the parser saves a detailed report and restarts
    itself, without an outside watchdog. Only stop.requested, a finished frontier or the
    request budget end it. A blocked result or an exception rebuilds the whole collection
    from its queue after a growing pause; each one leaves incidents/crash-*.json.
    """
    failures = 0
    while True:
        try:
            result = collect_once()
            error = None
        except Exception as exc:
            result = None
            error = exc
        if result is not None and result.get("status") != "blocked":
            return result
        if (directory / "stop.requested").exists():
            return result or {"status": "stopped", "stop_reason": "stop_file"}
        failures += 1
        delay = min(RESTART_MAX_SECONDS, 30 * 2 ** min(failures - 1, 5))
        crash_report(directory, error, result, failures, delay, argv)
        for _ in range(delay):
            if (directory / "stop.requested").exists():
                return {"status": "stopped", "stop_reason": "stop_file"}
            sleep(1)


def crash_report(directory, error, result, failures, delay, argv=None):
    """incidents/crash-<time>.json: everything an agent needs to debug one restart."""
    now = datetime.now(timezone.utc)
    try:
        checkpoint = read_json(directory / "checkpoint.json")
    except (OSError, ValueError):
        checkpoint = None
    report = {
        "recorded_at": now.isoformat(),
        "error": type(error).__name__ if error is not None else None,
        "message": str(error)[:4000] if error is not None else None,
        "traceback": traceback.format_exception(error) if error is not None else None,
        "result": result,
        "checkpoint": checkpoint,
        "consecutive_failures": failures,
        "restart_in_seconds": delay,
        "argv": list(argv) if argv is not None else None,
        "pid": os.getpid(),
    }
    try:
        (directory / INCIDENTS).mkdir(parents=True, exist_ok=True)
        write_json(
            directory / INCIDENTS / ("crash-" + now.strftime("%Y%m%dT%H%M%S%fZ") + ".json"),
            report,
        )
    except (OSError, TypeError, ValueError):
        pass
    telemetry.stage("перезапуск после сбоя", error=report["error"], restart_in=delay)


if __name__ == "__main__":
    raise SystemExit(main())
