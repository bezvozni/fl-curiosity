"""Freelancehunt scheduling over the existing Store; native savers own entity writes."""

from hashlib import sha256
from datetime import datetime
import json
import math
from pathlib import Path
import time
import uuid
from urllib.parse import urlsplit, urlunsplit

from ..artifacts import read_json, write_json
from ..model import Page, Record, Request
from ..store import LostClaim, Store
from . import parser
from .save_project import profile_url
from .store_v2 import prepare, save_employer, save_freelancer, save_project, save_showcase
from .shot_employer import employer_url
from .shot_freelancer import freelancer_url
from .shot_project import project_url
from .shot_showcase import SHOWCASE_URL


def entity(url):
    parts = urlsplit(url)
    clean = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    for language in ("ua", "ru", "en"):
        clean = clean.replace("freelancehunt.com/" + language + "/", "freelancehunt.com/", 1)
    if "/project/" in clean:
        canonical, identity = project_url(clean)
        return "project", str(identity), canonical
    if "/employer/" in clean:
        _, identity = employer_url(clean)
        return "employer", identity, profile_url(clean, "employer")
    if "/freelancer/" in clean:
        _, identity = freelancer_url(clean)
        return "freelancer", identity, profile_url(clean, "freelancer")
    match = SHOWCASE_URL.fullmatch(clean)
    if match:
        return "showcase", match[1], clean
    raise ValueError("unsupported_freelancehunt_entity")


def children(kind, data):
    urls = []
    if kind == "project":
        urls.extend(person["url"] for person in data.get("employers", []))
        urls.extend(bid["author"]["url"] for bid in data["bids"]["items"])
        urls.extend(
            item["source_url"] for item in data.get("showcase", []) if item.get("source_url")
        )
    elif kind == "freelancer":
        urls.extend(
            work["source_url"] for work in data["portfolio"]["items"] if work.get("source_url")
        )
    return list(dict.fromkeys(entity(url)[2] for url in urls))


class WatchStore:
    def __init__(self, folder, database, *, project_refresh=900, profile_refresh=86400):
        self.folder, self.database = Path(folder), Path(database)
        self.folder.mkdir(parents=True, exist_ok=True)
        identity = self.folder / "identity.json"
        if not identity.exists():
            write_json(identity, {"id": uuid.uuid4().hex})
        self.identity = read_json(identity)["id"]
        self.store = Store(self.folder / "queue.sqlite")
        # The controller polls the small task/index pages every tick. With
        # SQLite's default 2 MB cache they were re-read from a 3.8 GB file
        # under memory pressure, stalling dispatch for seconds per query.
        self.store.db.execute("PRAGMA cache_size=-32768")
        with self.store.db:
            self.store.db.execute(
                "CREATE TABLE IF NOT EXISTS fh_watch_priority("
                "url TEXT PRIMARY KEY,requested_at REAL NOT NULL)"
            )
            self.store.db.execute(
                "CREATE TABLE IF NOT EXISTS fh_watch_focus("
                "url TEXT PRIMARY KEY,requested_at REAL NOT NULL)"
            )
            self.store.db.execute(
                "CREATE TABLE IF NOT EXISTS fh_watch_replacements("
                "original_id INTEGER PRIMARY KEY REFERENCES tasks(id),"
                "replacement_id INTEGER NOT NULL UNIQUE REFERENCES tasks(id),"
                "original_json TEXT NOT NULL,created_at REAL NOT NULL)"
            )
            self.store.db.execute(
                "CREATE INDEX IF NOT EXISTS fh_watch_ready ON tasks(kind,status,ready_at,id)"
            )
            self.store.db.execute("CREATE INDEX IF NOT EXISTS fh_watch_url ON tasks(url,status)")
            self.store.db.execute(
                "CREATE INDEX IF NOT EXISTS fh_watch_project_refresh ON tasks(ready_at,url,id) "
                "WHERE kind='detail' AND status='done' "
                "AND url GLOB 'https://freelancehunt.com/project/*'"
            )
            self.store.db.execute(
                "CREATE INDEX IF NOT EXISTS fh_watch_source_records "
                "ON observations(platform,kind,record_id,task_id)"
            )
            self.store.db.execute(
                "CREATE INDEX IF NOT EXISTS fh_watch_capture ON records("
                "json_extract(data_json,'$.capture_kind'),kind)"
            )
        # Results go to a v2 database keyed by the site's ids; other versions are refused.
        prepare(self.database)
        self.refresh = {
            "project": project_refresh,
            "employer": profile_refresh,
            "freelancer": profile_refresh,
            "showcase": 30 * 86400,
        }
        self.detail_lane = 0

    def close(self):
        self.store.close()

    def recover(self):
        # The caller owns the OS lock for this queue. No previous controller can
        # still own HTTP threads; paid-outcome guards remain in Antibot Bypass.
        with self.store.db:
            for row in self.store.db.execute(
                "SELECT id FROM tasks WHERE status='running'"
            ).fetchall():
                captured = self.capture_path(row).exists()
                self.store.db.execute(
                    "UPDATE tasks SET status=?,error=?,owner=NULL,lease_until=NULL WHERE id=?",
                    (
                        "pending" if captured else "blocked",
                        None if captured else "watch_interrupted",
                        row["id"],
                    ),
                )

    def keep_claim(self, task, *, seconds=600, now=None):
        """Keep this controller's active queue claim; never extend a Hub lease.

        A sleeping PC can expire wall-clock claims while the sole controller
        still holds its OS lock. Restore only the identical in-flight attempt,
        without another network call or incrementing attempts. A changed owner,
        expiry or status is an actual ownership loss and must remain an error.
        """
        now = time.time() if now is None else now
        if not math.isfinite(now) or not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("invalid_watch_claim_time")
        if task["lease_until"] > now:
            if task["lease_until"] - now <= 60:
                self.store.renew(task, seconds=seconds, now=now)
            return
        expires = now + seconds
        with self.store.db:
            changed = self.store.db.execute(
                "UPDATE tasks SET lease_until=? WHERE id=? AND status='running' "
                "AND owner=? AND attempts=? AND lease_until=?",
                (expires, task["id"], task["owner"], task["attempts"], task["lease_until"]),
            )
            if changed.rowcount != 1:
                raise LostClaim("In-flight watch claim changed during suspension")
        task["lease_until"] = expires

    def wanted(self, url):
        kind, identity, url = entity(url)
        unfinished = self.store.db.execute(
            "SELECT * FROM tasks WHERE kind='detail' AND url=? AND status!='done'",
            (url,),
        ).fetchall()
        if any(not self._replacement_complete(task) for task in unfinished):
            return False
        row = self.store.db.execute(
            "SELECT last_seen_at,json_extract(data_json,'$.data.observed_at') FROM records WHERE platform=? AND kind=? AND record_id=? "
            "AND json_extract(data_json,'$.capture_kind')='detail'",
            (parser.NAME, kind, identity),
        ).fetchone()
        if row is None:
            return True
        observed = (
            datetime.fromisoformat(row[1].replace("Z", "+00:00")).timestamp() if row[1] else row[0]
        )
        return time.time() - observed >= self.refresh[kind]

    def _replacement_complete(self, task):
        # A second crash can interrupt an explicit replacement too. Follow only
        # audited same-URL repairs, leaving every original attempt immutable.
        seen = set()
        while task["id"] not in seen:
            seen.add(task["id"])
            if task["status"] == "done":
                return True
            if (task["status"], task["error"]) not in (
                ("failed", "watch_schema"),
                ("blocked", "watch_interrupted"),
            ):
                return False
            task = self.store.db.execute(
                "SELECT t.* FROM tasks t JOIN fh_watch_replacements repair "
                "ON t.id=repair.replacement_id WHERE repair.original_id=? AND t.url=?",
                (task["id"], task["url"]),
            ).fetchone()
            if task is None:
                return False
        return False

    def prioritize(self, urls, *, focus=False):
        """Keep pending dependencies ahead of unrelated backfill in their lane."""
        urls = list(dict.fromkeys(entity(url)[2] for url in urls))
        with self.store.db:
            self.store.db.executemany(
                "INSERT OR IGNORE INTO fh_watch_priority(url,requested_at) VALUES(?,?)",
                [(url, time.time()) for url in urls],
            )
            if focus:
                self.store.db.executemany(
                    "INSERT OR IGNORE INTO fh_watch_focus(url,requested_at) VALUES(?,?)",
                    [(url, time.time()) for url in urls],
                )

    def replace_schema_failure(self, snapshot):
        """Explicit operator recovery under the queue OS lock; never replay an old POST."""
        return self._replace_profile_failure(snapshot, "failed", "watch_schema", "schema_repair")

    def replace_interrupted_profile(self, snapshot):
        """Start a selected independent profile run; preserve the interrupted outcome."""
        return self._replace_profile_failure(
            snapshot, "blocked", "watch_interrupted", "interrupted_repair"
        )

    def _replace_profile_failure(self, snapshot, status, reason, prefix):
        db = self.store.db
        with db:
            # One transaction keeps creation and its provenance inseparable. Store.start
            # commits its own transaction and cannot be nested around this repair record.
            db.execute("BEGIN IMMEDIATE")
            original = db.execute("SELECT * FROM tasks WHERE id=?", (snapshot["id"],)).fetchone()
            if original is None or dict(original) != snapshot:
                raise ValueError(prefix + "_snapshot_changed")
            if (
                original["kind"] != "detail"
                or original["status"] != status
                or original["error"] != reason
                or original["owner"] is not None
                or original["lease_until"] is not None
                or entity(original["url"])[0] not in ("employer", "freelancer")
            ):
                requirement = (
                    "failed_profile" if reason == "watch_schema" else "interrupted_profile"
                )
                raise ValueError(prefix + "_requires_" + requirement)
            previous = db.execute(
                "SELECT replacement_id FROM fh_watch_replacements WHERE original_id=?",
                (original["id"],),
            ).fetchone()
            if previous is not None:
                return previous[0]
            if self.capture_path(original).exists():
                raise ValueError(prefix + "_capture_requires_recovery")
            if db.execute(
                "SELECT 1 FROM tasks WHERE url=? AND status='running'", (original["url"],)
            ).fetchone():
                raise ValueError(prefix + "_profile_is_running")
            now, run_id = time.time(), uuid.uuid4().hex
            db.execute(
                "INSERT INTO runs(id,platform,source,started_at,updated_at,status,mode,scope) "
                "VALUES(?,?,?,?,?,'running','live','profile_repair')",
                (run_id, parser.NAME, original["url"], now, now),
            )
            replacement = db.execute(
                "INSERT INTO tasks(run_id,url,kind) VALUES(?,?,'detail')",
                (run_id, original["url"]),
            ).lastrowid
            db.execute(
                "INSERT INTO fh_watch_replacements VALUES(?,?,?,?)",
                (original["id"], replacement, json.dumps(snapshot, sort_keys=True), now),
            )
            db.execute(
                "INSERT OR IGNORE INTO fh_watch_priority VALUES(?,?)", (original["url"], now)
            )
            db.execute("INSERT OR IGNORE INTO fh_watch_focus VALUES(?,?)", (original["url"], now))
        return replacement

    def discovery_task(self, interval):
        source = parser.start_url()
        last = self.store.db.execute(
            "SELECT started_at FROM runs WHERE source=? ORDER BY started_at DESC LIMIT 1",
            (source,),
        ).fetchone()
        head_pending = self.store.db.execute(
            "SELECT 1 FROM tasks WHERE url=? AND kind='listing' AND status!='done' "
            "AND coalesce(error,'') NOT IN "
            "('watch_interrupted','watch_acquire_unknown','watch_release_unknown') LIMIT 1",
            (source,),
        ).fetchone()
        # A later read-only feed poll is an independent run. Keep an older
        # uncertain acquisition or release quarantined; never reclaim its task or POST.
        if not head_pending and (last is None or time.time() >= last[0] + interval):
            self.store.start(parser.NAME, source, fresh=True, scope="full")
        row = self.store.db.execute(
            "SELECT run_id FROM tasks WHERE kind='listing' AND status='pending' AND ready_at<=? "
            "ORDER BY (url=?) DESC,id LIMIT 1",
            (time.time(), source),
        ).fetchone()
        return (
            self.store.claim(row[0], "fh-source", seconds=600, kinds=("listing",)) if row else None
        )

    def finish_discovery(self, task, body, status, effective):
        page = parser.parse(body, effective, "listing")
        known = all(
            self.store.db.execute(
                "SELECT 1 FROM records WHERE platform=? AND kind='project' AND record_id=?",
                (parser.NAME, record.id),
            ).fetchone()
            for record in page.records
        )
        followups = [] if known else page.followups
        for record in page.records:
            url = entity(record.url)[2]
            deadline = record.data.get("attributes", {}).get("expired_at")
            if self.wanted(url) and not self.captured_after_deadline(record.id, deadline):
                followups.append(Request(url, "detail"))
        self.keep_claim(task)
        self.store.finish(task, Page(page.records, followups), body, status_code=status)
        return len(page.records)

    def captured_after_deadline(self, identity, deadline):
        if not deadline:
            return False
        previous = self.store.db.execute(
            "SELECT json_extract(data_json,'$.data.observed_at') FROM records "
            "WHERE platform=? AND kind='project' AND record_id=? "
            "AND json_extract(data_json,'$.capture_kind')='detail'",
            (parser.NAME, identity),
        ).fetchone()
        if previous and previous[0]:
            try:
                expires = datetime.fromisoformat(deadline.replace("Z", "+00:00"))
                observed = datetime.fromisoformat(previous[0].replace("Z", "+00:00"))
                return (
                    expires.tzinfo is not None
                    and observed.tzinfo is not None
                    and observed >= expires
                )
            except (ValueError, TypeError, AttributeError):
                pass
        return False

    def next_job(self):
        kinds = ("project", "employer", "freelancer", "showcase")
        # Explicit finite repair targets use free HTML slots before backfill.
        # Their normal retry deadline still determines eligibility; if none is
        # ready, the ordinary four-lane scheduler continues below.
        row = self.store.db.execute(
            "SELECT t.id,t.run_id FROM tasks t JOIN fh_watch_focus focus ON focus.url=t.url "
            "WHERE t.kind='detail' AND t.status='pending' AND t.ready_at<=? "
            "ORDER BY focus.requested_at,t.id LIMIT 1",
            (time.time(),),
        ).fetchone()
        if row is not None:
            return self._claim_job(row)
        row = None
        for offset in range(len(kinds)):
            lane = (self.detail_lane + offset) % len(kinds)
            prefix = "showcase/work" if kinds[lane] == "showcase" else kinds[lane]
            ordering = (
                "(r.source=?) DESC,r.started_at DESC,t.id" if kinds[lane] == "project" else "t.id"
            )
            row = self.store.db.execute(
                "SELECT t.id,t.run_id FROM tasks t JOIN runs r ON r.id=t.run_id "
                "LEFT JOIN fh_watch_priority priority ON priority.url=t.url "
                "WHERE t.kind='detail' AND t.status='pending' AND t.ready_at<=? "
                "AND t.url GLOB ? ORDER BY (priority.url IS NOT NULL) DESC,"
                "priority.requested_at," + ordering + " LIMIT 1",
                (
                    time.time(),
                    "https://freelancehunt.com/" + prefix + "/*",
                    *((parser.start_url(),) if kinds[lane] == "project" else ()),
                ),
            ).fetchone()
            if row is not None:
                self.detail_lane = (lane + 1) % len(kinds)
                break
        if row is None:
            return None
        return self._claim_job(row)

    def _claim_job(self, row):
        # Rotate a selected URL before claiming it under the owning queue lock.
        # Even repeated pre-request deferrals must let untried peers advance.
        # If this write fails, no new task has been claimed or HTTP started.
        # The clock may not advance between two calls, so the URL goes strictly last.
        with self.store.db:
            for table in ("fh_watch_priority", "fh_watch_focus"):
                self.store.db.execute(
                    "UPDATE " + table + " SET requested_at=max(?,"
                    "(SELECT max(requested_at) FROM " + table + ")+0.000001) WHERE url=("
                    "SELECT url FROM tasks WHERE id=? AND status='pending')",
                    (time.time(), row["id"]),
                )
        task = self.store.claim(
            row["run_id"], "fh-html", seconds=3600, kinds=("detail",), task_id=row["id"]
        )
        if task is None:
            return None
        kind, _, url = entity(task["url"])
        return {"kind": kind, "target": url, "task": task}

    def capture_path(self, task):
        return self.folder / "captures" / (str(task["id"]) + ".json")

    def archive_raw(self, worker, job, raw):
        encoded = json.dumps(raw, ensure_ascii=False, sort_keys=True).encode("utf-8")
        path = self.folder / "raw" / (sha256(encoded).hexdigest() + ".json")
        if not path.exists():
            write_json(path, raw)
        elif read_json(path) != raw:
            raise ValueError("raw_capture_collision")
        job.setdefault("raw_paths", []).append(path.relative_to(self.folder).as_posix())

    def finish_entity(self, job, data=None):
        task = job["task"]
        path = self.capture_path(task)
        if data is not None:
            capture = {
                "format": "freelancehunt-entity-v1",
                "task_id": task["id"],
                "url": task["url"],
                "kind": job["kind"],
                "data": data,
                "raw_paths": job.get("raw_paths", []),
            }
            if path.exists() and read_json(path) != capture:
                raise ValueError("entity_capture_collision")
            if not path.exists():
                write_json(path, capture)
        capture = read_json(path)
        if (capture["task_id"], capture["url"], capture["kind"]) != (
            task["id"],
            task["url"],
            job["kind"],
        ):
            raise ValueError("entity_capture_identity_mismatch")
        kind, identity, url = entity(task["url"])
        data = capture["data"]
        data_url = data["source_url"] if kind == "showcase" else data["url"]
        if entity(data_url)[:2] != (kind, identity):
            raise ValueError("entity_payload_identity_mismatch")
        key = f"{self.identity}:{task['id']}"
        if kind == "project":
            save_project([data], self.database, acquisition_id=key)
        elif kind == "employer":
            save_employer(data, self.database, acquisition_id=key)
        elif kind == "freelancer":
            save_freelancer(data, self.database, acquisition_id=key)
        else:
            save_showcase(data, database=self.database, acquisition_id=key)
        title = data.get("title") or data.get("name") or identity
        dependencies = children(kind, data)
        followups = [Request(child, "detail") for child in dependencies if self.wanted(child)]
        # Persist priority before Store.finish: a commit-gap recovery repeats this
        # idempotently before enqueuing the same dependencies without network.
        self.prioritize(dependencies)
        page = Page([Record(identity, kind, title, url, data=data)], followups)
        self.keep_claim(task)
        self.store.finish(task, page, path.read_bytes())
        with self.store.db:
            self.store.db.execute("DELETE FROM fh_watch_priority WHERE url=?", (task["url"],))
            self.store.db.execute("DELETE FROM fh_watch_focus WHERE url=?", (task["url"],))
        if kind == "project":
            with self.store.db:
                self.store.db.execute(
                    "UPDATE tasks SET ready_at=? WHERE id=?",
                    (time.time() + self.refresh["project"], task["id"]),
                )
        self.store.summary(task["run_id"])
        return kind

    def refresh_due(self):
        rows = self.store.db.execute(
            # The planner preferred fh_watch_ready and read every done detail
            # row (6 s cold on the live queue); the partial index is exact.
            "SELECT t.url FROM tasks t INDEXED BY fh_watch_project_refresh "
            "WHERE t.kind='detail' AND t.status='done' "
            "AND t.url GLOB 'https://freelancehunt.com/project/*' AND t.ready_at<=? "
            "AND t.id=(SELECT max(newer.id) FROM tasks newer WHERE newer.url=t.url)",
            (time.time(),),
        ).fetchall()
        for row in rows:
            kind, identity, url = entity(row[0])
            native = self.store.db.execute(
                "SELECT json_extract(o.data_json,'$.data.attributes.expired_at') "
                "FROM observations o JOIN tasks t ON t.id=o.task_id "
                "WHERE o.platform=? AND o.kind='project' AND o.record_id=? "
                "AND t.kind='listing' ORDER BY o.task_id DESC LIMIT 1",
                (parser.NAME, identity),
            ).fetchone()
            if native and self.captured_after_deadline(identity, native[0]):
                continue
            if self.wanted(url):
                self.store.start(parser.NAME, url, fresh=True, kind="detail", scope="detail")

    def fail(self, task, failure):
        self.keep_claim(task)
        reason = failure["reason"]
        if reason == "watch_solver_attempt_unresolved":
            record = {
                "format": "freelancehunt-unresolved-attempt-v1",
                "task_id": task["id"],
                "attempt": task["attempts"],
                "url": task["url"],
                "task_kind": task["kind"],
                "outcome": "unknown",
                "submission_attempted": True,
                "independent_requests_allowed": True,
                "automatic_original_retry": False,
                "failure": failure,
            }
            path = self.folder / "unknown-attempts" / f"{task['id']}-{task['attempts']}.json"
            if path.exists():
                if read_json(path).get("record") != record:
                    raise ValueError("unresolved_attempt_history_collision")
            else:
                write_json(path, {"record": record, "recorded_at": time.time()})
        if reason == "watch_maintenance":
            self.store.defer_maintenance(task, ready_at=time.time() + failure["retry_after"])
            return
        body_path = failure.get("body_path")
        body = (self.folder / body_path).read_bytes() if body_path else None
        self.store.fail(
            task,
            reason,
            permanent=True,
            blocked=failure.get("blocked", False),
            body=body,
            status_code=failure.get("http_status") or 0,
        )
        if failure.get("retry_after") is not None:
            with self.store.db:
                self.store.db.execute(
                    "UPDATE tasks SET ready_at=? WHERE id=?",
                    (time.time() + failure["retry_after"], task["id"]),
                )

    def retry_due(self):
        # Only outcomes classified before persistence are eligible. Unknown
        # acquire/release/payment results and schema failures stay quarantined.
        # The exact new public unresolved-attempt contract permits a later
        # independent request; its previous outcome is kept in unknown-attempts.
        with self.store.db:
            self.store.db.execute(
                "UPDATE tasks SET status='pending',owner=NULL,lease_until=NULL "
                "WHERE status IN ('blocked','failed') AND ready_at<=? AND error IN "
                "('watch_network','watch_access','watch_rate_limit','watch_maintenance',"
                "'watch_solver_known_failure','watch_solver_wait','watch_lease_expired','watch_storage',"
                "'watch_solver_attempt_unresolved')",
                (time.time(),),
            )

    def snapshot(self):
        queue = {
            row[0]: row[1]
            for row in self.store.db.execute("SELECT status,count(*) FROM tasks GROUP BY status")
        }
        records = {
            row[0]: row[1]
            for row in self.store.db.execute(
                "SELECT kind,count(*) FROM records WHERE json_extract(data_json,'$.capture_kind')='detail' GROUP BY kind"
            )
        }
        source_projects = self.store.db.execute(
            "SELECT count(*) FROM records WHERE platform=? AND kind='project'", (parser.NAME,)
        ).fetchone()[0]
        source_pages = self.store.db.execute(
            "SELECT count(*) FROM tasks WHERE kind='listing' AND status='done'"
        ).fetchone()[0]
        in_flight = self.store.db.execute(
            "SELECT count(*) FROM tasks WHERE kind='detail' AND status='running'"
        ).fetchone()[0]
        return {
            "queue": queue,
            "entities": records,
            "source_projects": source_projects,
            "source_pages": source_pages,
            "in_flight": in_flight,
        }
