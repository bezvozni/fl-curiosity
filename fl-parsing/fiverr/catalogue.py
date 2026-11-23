"""Resume a public Fiverr catalogue crawl and download its observed media through Hub."""

import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import uuid

from .. import telemetry
from ..artifacts import read_json, run_lock, write_json
from ..parallel import execute_queue
from ..runner import collect, wait_for_maintenance
from ..network import get as hub_get
from ..store import Store
from ..transport import HubTransport, SolveBudget
from . import fiverr_observations as observations
from . import parser
from . import fiverr_resources
from .fiverr_contracts import RAW, VERSION, save_artifact
from .fiverr_gig_writer import save_gig
from .fiverr_media import ALLOWED_HOSTS, download
from .fiverr_producer_registry import register_parser

DIRECTORY = "https://www.fiverr.com/categories"
SUCCESS = ("downloaded", "reused_in_run", "reused_cached")


class Catalogue:
    """Own only this collection's queue, projections, files and checkpoint."""

    def __init__(self, directory, *, transport_factory=None):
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
        self.queue = Store(self.directory / "queue.sqlite")
        with self.queue.db:
            self.queue.db.execute(
                "CREATE INDEX IF NOT EXISTS catalogue_task_url ON tasks(url,kind)"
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
        self.prefix = "catalogue:" + self.config["id"] + ":"
        self.transport_factory = transport_factory or (lambda: HubTransport(parser.DOMAINS))
        self.requests_this_invocation = 0
        checkpoint = self.directory / "checkpoint.json"
        self.source_cursor = (
            read_json(checkpoint).get("source_cursor", 0) if checkpoint.exists() else 0
        )
        if type(self.source_cursor) is not int or self.source_cursor < 0:
            raise ValueError("invalid_catalogue_source_cursor")

    def close(self):
        self.queue.close()

    def stopped(self):
        return (self.directory / "stop.requested").exists()

    def verify_files(self):
        """A historical success is not evidence that its local file still exists."""
        with observations.connection(self.database) as db:
            rows = db.execute(
                "SELECT local_path,file_sha256,MAX(byte_size) FROM ("
                "SELECT * FROM download_events UNION ALL SELECT * FROM portfolio_download_events) "
                "WHERE status IN (?,?,?) GROUP BY local_path,file_sha256",
                SUCCESS,
            )
            for path, digest, size in rows:
                if self.stopped():
                    return False
                local = Path(path)
                if not local.is_file() or local.stat().st_size != size:
                    raise ValueError("catalogue_cache_missing_or_changed")
                with local.open("rb") as handle:
                    if hashlib.file_digest(handle, "sha256").hexdigest() != digest:
                        raise ValueError("catalogue_cache_missing_or_changed")
        return True

    def run_id(self, url):
        previous = self.queue.db.execute("SELECT id FROM runs WHERE source=?", (url,)).fetchone()
        return previous[0] if previous else self.queue.start(parser.NAME, url)

    def bootstrap(self):
        """Keep the actual directory response, then give each category an isolated queue."""
        run_id = self.run_id(DIRECTORY)
        done = self.queue.db.execute(
            "SELECT body FROM responses JOIN tasks ON tasks.id=responses.task_id "
            "WHERE run_id=? AND tasks.status='done' AND tasks.url=?",
            (run_id, DIRECTORY),
        ).fetchone()
        if done is None:
            transport = self.transport_factory()
            try:
                result = collect(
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
            if result["status"] != "complete":
                return False
            done = self.queue.db.execute(
                "SELECT body FROM responses JOIN tasks ON tasks.id=responses.task_id WHERE run_id=?",
                (run_id,),
            ).fetchone()
        page = parser.parse(done[0], DIRECTORY)
        for request in page.followups:
            self.run_id(request.url)
        return True

    def followups(self, page, task):
        """Share detail captures across categories while preserving every listing observation."""
        selected = []
        for request in page.followups:
            if (
                request.kind == "detail"
                and self.queue.db.execute(
                    "SELECT 1 FROM tasks WHERE kind='detail' AND url=? LIMIT 1", (request.url,)
                ).fetchone()
            ):
                continue
            selected.append(request)
        return selected

    def eligible_runs(self):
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

    def global_error(self):
        """Stop uncertain outcomes and account failures, retaining completed object failures."""
        queue_error = (
            self.queue.db.execute(
                "SELECT error FROM tasks WHERE status IN ('blocked','failed') "
                "AND (error='Hub lease acquisition outcome unknown' "
                "OR (error LIKE 'Solver failed:%' "
                "AND error!='Solver failed: SolverError: impulse_task_terminal_failure') "
                "OR error LIKE '%SolverUnsettled%') LIMIT 1"
            ).fetchone()
            is not None
        )
        with observations.connection(self.database) as db:
            media_error = (
                db.execute(
                    "SELECT 1 FROM (SELECT error FROM download_events UNION ALL "
                    "SELECT error FROM portfolio_download_events) "
                    "WHERE error='hub_acquisition_unknown' LIMIT 1"
                ).fetchone()
                is not None
            )
        return queue_error or media_error

    def project_details(self, limit=256):
        """Project already committed HTTP captures without a second request or changed IDs."""
        rows = self.queue.db.execute(
            "SELECT t.id,t.url,r.body,r.fetched_at,r.status_code FROM tasks t "
            "JOIN responses r ON r.task_id=t.id WHERE t.kind='detail' AND t.status='done' "
            "AND EXISTS(SELECT 1 FROM observations page WHERE page.task_id=t.id AND page.kind='gig') "
            "AND NOT EXISTS(SELECT 1 FROM details.observations o "
            "WHERE o.observation_id=? || t.id) ORDER BY t.id LIMIT ?",
            (self.prefix, limit),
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
        rows = self.queue.db.execute(
            "SELECT t.id,t.url,r.fetched_at,p.record_id,p.data_json FROM tasks t "
            "JOIN responses r ON r.task_id=t.id JOIN observations p ON p.task_id=t.id "
            "WHERE t.status='done' AND p.kind='portfolio_project' AND NOT EXISTS("
            "SELECT 1 FROM details.observations o WHERE o.observation_id=? || t.id || ':' || p.record_id) "
            "ORDER BY t.id LIMIT ?",
            (self.prefix + "resource:", limit),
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
        with observations.connection(self.database) as db:
            return db.execute(
                f"SELECT l.url,MIN(l.observation_id) FROM {links} l "
                f"WHERE l.requires_resolution=0 AND NOT EXISTS(SELECT 1 FROM {events} d "
                "WHERE d.media_link_id=l.row_id AND d.status IN (?,?,?)) "
                f"AND (SELECT COUNT(*) FROM {events} d WHERE d.media_link_id=l.row_id "
                "AND COALESCE(d.error,'')!='hub_maintenance')<3 "
                "GROUP BY l.url ORDER BY MIN(l.rowid) LIMIT ?",
                (*SUCCESS, limit),
            ).fetchall()

    def download_media(
        self, *, workers=4, limit=32, max_bytes=512 * 1024 * 1024, requester=None, namespace="gig"
    ):
        candidates = self.media_candidates(limit, namespace)
        if not candidates:
            return None
        if requester is None:
            requester = lambda url, **options: hub_get(
                url,
                domains=tuple(ALLOWED_HOSTS),
                max_bytes=min(max_bytes, 256 * 1024 * 1024),
                maintenance_wait_seconds=0,
            )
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
        extra.setdefault("requests_this_invocation", self.requests_this_invocation)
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
            if not self.verify_files():
                return self.snapshot("stopped", stop_reason="stop_file")
        except ValueError:
            return self.snapshot("blocked", stop_reason="cache_missing_or_changed")
        if not self.bootstrap():
            return self.snapshot("blocked", stop_reason="directory_unavailable")
        processed = 0
        while not self.stopped():
            if shutil.disk_usage(self.directory).free < min_free_bytes:
                return self.snapshot("paused", stop_reason="disk_space")
            self.project_details()
            self.project_resources()
            if self.global_error():
                return self.snapshot("blocked", stop_reason="uncertain_acquisition_or_solver")
            media_result = self.download_media(workers=media_workers, requester=media_requester)
            if self.global_error():
                return self.snapshot("blocked", stop_reason="uncertain_acquisition_or_solver")
            if self.stopped():
                break
            if media_result and any(
                event.get("error") == "hub_maintenance" for event in media_result["events"]
            ):
                wait_for_maintenance(self.stopped)
                continue
            media_result = self.download_media(
                workers=media_workers, requester=media_requester, namespace="portfolio"
            )
            if self.global_error():
                return self.snapshot("blocked", stop_reason="uncertain_acquisition_or_solver")
            if self.stopped():
                break
            if media_result and any(
                event.get("error") == "hub_maintenance" for event in media_result["events"]
            ):
                wait_for_maintenance(self.stopped)
                continue
            runs = self.eligible_runs()
            remaining = None if max_requests is None else max_requests - processed
            if remaining is not None and remaining <= 0:
                return self.snapshot("paused", stop_reason="request_budget")
            if not runs:
                if (
                    self.media_candidates(1)
                    or self.media_candidates(1, "portfolio")
                    or self.project_details()
                    or self.project_resources()
                ):
                    continue
                terminal = self.queue.db.execute(
                    "SELECT 1 FROM tasks WHERE status IN ('failed','blocked') LIMIT 1"
                ).fetchone()
                return self.snapshot(
                    "partial" if terminal else "frontier_exhausted",
                    stop_reason="partition_errors" if terminal else "observed_frontier_exhausted",
                )
            budget = batch_requests if remaining is None else min(batch_requests, remaining)
            offset = self.source_cursor % len(runs)
            runs = runs[offset:] + runs[:offset]
            self.snapshot("running", requests_this_invocation=processed)
            try:
                result = execute_queue(
                    self.queue,
                    parser,
                    runs,
                    workers=workers,
                    transport_factory=self.transport_factory,
                    max_requests=budget,
                    pause=pause,
                    phase="interleaved",
                    followup_policy=self.followups,
                    stop_requested=lambda: self.stopped() or self.global_error(),
                    continue_on_error=True,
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
        self.project_details()
        self.project_resources()
        return self.snapshot("stopped", stop_reason="stop_file")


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
    cli.add_argument("--max-solves", type=int, default=4)
    args = cli.parse_args(argv)
    if (
        not 1 <= args.workers <= 64
        or not 1 <= args.media_workers <= 256
        or args.batch_requests < 1
        or args.max_requests is not None
        and args.max_requests < 1
        or args.pause < 0
        or args.min_free_gib < 1
        or args.max_solves < 1
    ):
        cli.error("invalid collection limits")
    solve_budget = SolveBudget(args.max_solves)

    def make_transport():
        solver = None
        if args.solve_challenges:
            from antibot_bypass import create_solver

            solver = create_solver("fiverr")
        return HubTransport(parser.DOMAINS, solver=solver, solve_budget=solve_budget)

    with run_lock(args.directory / ".owner"):
        with telemetry.observe("fiverr", "fl_parsing.fiverr.catalogue"):
            catalogue = Catalogue(args.directory, transport_factory=make_transport)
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
