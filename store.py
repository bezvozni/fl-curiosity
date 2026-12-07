"""SQLite is the source of truth for requests, responses and records.

One program works on a queue at a time. A response, all its records, discovered
tasks and task completion commit in a single transaction. No historical DB is opened
or changed: this schema belongs to the restored collector only.
"""

from dataclasses import asdict
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
import time
import uuid
import zlib

from . import instance, telemetry
from .model import ParseError

# Kept response bodies (Store(keep_bodies=...)) are zlib-compressed behind this marker, about
# ten times smaller for HTML. Rows without it are read as they are. sha256 is of the raw body.
PACKED = b"\x00zlib\x00"

# One retry rule for every page (Ars, 2026-12-06): any failure returns the page to the
# queue after 1 min, 5 min, 30 min, 2 h and 1 day. A page the site says does not exist
# (HTTP 404/410, or a platform's own GONE_ERRORS such as a closed job) is final at once.
#
# Pages misbehave all the time on the network (Ars, 2026-12-07): a redirect elsewhere, an
# unknown layout, an odd status. None of them stops collection or retries forever: after the
# last pause the page is given up as 'failed' with its last error, and its incident keeps both
# URLs, the status, the body and the time for a parser fix.
RETRY_PAUSES = (60, 300, 1800, 7200, 86400)
GONE_STATUSES = (404, 410)


def given_up(attempts):
    """True when this failed attempt was the last one: every pause has been waited."""
    return attempts > len(RETRY_PAUSES)


def retry_pause(attempts):
    """Pause before the next try after this many attempts (at least one)."""
    return RETRY_PAUSES[min(max(attempts, 1), len(RETRY_PAUSES)) - 1]


def pack(body):
    return PACKED + zlib.compress(body, 6)


def unpack(value):
    """Raw response body from a stored value, packed or not; anything else is returned as is."""
    if isinstance(value, memoryview):
        value = bytes(value)
    if isinstance(value, bytes) and value.startswith(PACKED):
        return zlib.decompress(value[len(PACKED) :])
    return value


class Row(sqlite3.Row):
    """sqlite3.Row whose column named body comes back unpacked, by name, index or iteration."""

    def __getitem__(self, key):
        value = super().__getitem__(key)
        if isinstance(key, int):
            key = self.keys()[key]
        if key == "body":
            return unpack(value)
        return value

    def __iter__(self):
        for index in range(len(self)):
            yield self[index]


SCHEMA = """
CREATE TABLE collector_schema(version INTEGER NOT NULL);
INSERT INTO collector_schema VALUES(2);
CREATE TABLE runs(
 id TEXT PRIMARY KEY, platform TEXT NOT NULL, source TEXT NOT NULL,
 started_at REAL NOT NULL, updated_at REAL NOT NULL, status TEXT NOT NULL,
 mode TEXT NOT NULL CHECK(mode IN ('live','replay')),scope TEXT NOT NULL);
CREATE INDEX run_source ON runs(platform,source,mode,started_at);
CREATE TABLE tasks(
 id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
 url TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
 attempts INTEGER NOT NULL DEFAULT 0, ready_at REAL NOT NULL DEFAULT 0,
 owner TEXT, error TEXT,
 UNIQUE(run_id,url,kind));
CREATE INDEX task_queue ON tasks(run_id,status,ready_at,id);
CREATE INDEX task_url ON tasks(url,kind,status);
CREATE INDEX task_ready ON tasks(kind,status,error,ready_at);
CREATE TABLE responses(
 task_id INTEGER PRIMARY KEY REFERENCES tasks(id), fetched_at REAL NOT NULL,
 status_code INTEGER NOT NULL, sha256 TEXT NOT NULL, body BLOB NOT NULL);
CREATE TABLE records(
 platform TEXT NOT NULL, kind TEXT NOT NULL, record_id TEXT NOT NULL,
 title TEXT NOT NULL, url TEXT NOT NULL, description TEXT NOT NULL,
 published_at TEXT, first_seen_at REAL NOT NULL, last_seen_at REAL NOT NULL,
 data_json TEXT NOT NULL, PRIMARY KEY(platform,kind,record_id));
CREATE TABLE observations(
 task_id INTEGER NOT NULL REFERENCES tasks(id), platform TEXT NOT NULL,
 kind TEXT NOT NULL, record_id TEXT NOT NULL, data_json TEXT NOT NULL,
 PRIMARY KEY(task_id,platform,kind,record_id));
"""


class LostClaim(RuntimeError):
    pass


class Store:
    def __init__(self, path, *, keep_bodies=None):
        """keep_bodies=None stores every response body as is (the old behaviour).

        A set of task kinds keeps only those bodies, compressed, and only the latest done one of
        each run; other responses keep their status, time and sha256 with an empty body. The page's data is taken at collection
        time, so a later re-parse needs a parser fix and a fresh request, not an archive.
        """
        self.keep_bodies = None if keep_bodies is None else frozenset(keep_bodies)
        self.path = Path(path)
        instance.check_database(self.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=30)
        self.db.row_factory = Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            tables = {
                r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            if not tables:
                # Execute individual statements without executescript's implicit commit.
                for statement in SCHEMA.split(";"):
                    if statement.strip():
                        self.db.execute(statement)
            elif "collector_schema" not in tables:
                raise ValueError("Refusing to modify an unrelated database")
            version = self.db.execute("SELECT version FROM collector_schema").fetchone()[0]
            if version == 1:
                self.db.execute("ALTER TABLE runs ADD COLUMN scope TEXT NOT NULL DEFAULT 'full'")
                self.db.execute("UPDATE collector_schema SET version=2")
                version = 2
            if version != 2:
                raise ValueError("Unsupported collector schema")
            # Lookups of a page's tasks by URL (Upwork refresh scheduling); older queues
            # get the index on first open.
            self.db.execute("CREATE INDEX IF NOT EXISTS task_url ON tasks(url,kind,status)")
            # Due tasks of one kind across all runs (Upwork detail scheduling).
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS task_ready ON tasks(kind,status,error,ready_at)"
            )
            self.db.commit()
        except BaseException:
            self.db.rollback()
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def start(
        self,
        platform,
        source,
        *,
        fresh=False,
        mode="live",
        retry_failed=False,
        kind="listing",
        scope="full",
        run_id=None,
    ):
        now = time.time()
        self.db.execute("BEGIN IMMEDIATE")
        try:
            row = (
                self.db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
                if run_id is not None
                else None
            )
            if run_id is not None and (
                fresh
                or row is None
                or (row["platform"], row["source"], row["mode"], row["scope"])
                != (platform, source, mode, scope)
            ):
                raise ValueError("run_identity_mismatch")
            row = (
                row
                if run_id is not None
                else (
                    None
                    if fresh
                    else self.db.execute(
                        """SELECT * FROM runs WHERE platform=?
                AND source=? AND mode=? AND scope=? AND status!='complete'
                AND EXISTS(SELECT 1 FROM tasks WHERE tasks.run_id=runs.id AND tasks.status!='done')
                ORDER BY started_at DESC LIMIT 1""",
                        (platform, source, mode, scope),
                    ).fetchone()
                )
            )
            if row:
                run_id = row["id"]
                if retry_failed:
                    self.db.execute(
                        "UPDATE tasks SET status='pending',attempts=0,ready_at=0,error=NULL WHERE run_id=? AND status='failed'",
                        (run_id,),
                    )
                self.db.execute(
                    "UPDATE runs SET status='running',updated_at=? WHERE id=?", (now, run_id)
                )
            else:
                run_id = uuid.uuid4().hex
                self.db.execute(
                    "INSERT INTO runs VALUES(?,?,?,?,?,?,?,?)",
                    (run_id, platform, source, now, now, "running", mode, scope),
                )
                self.db.execute(
                    "INSERT INTO tasks(run_id,url,kind) VALUES(?,?,?)", (run_id, source, kind)
                )
            self.db.commit()
            return run_id
        except BaseException:
            self.db.rollback()
            raise

    def reset_running(self, run_ids):
        """Return tasks that a killed program left marked as running to the queue.

        Call it before the first claim: one program works on a queue at a time,
        so nothing can really be running yet.
        """
        with self.db:
            self.db.executemany(
                "UPDATE tasks SET status='pending',owner=NULL WHERE run_id=? AND status='running'",
                [(run_id,) for run_id in run_ids],
            )

    def claim(self, run_id, owner, *, now=None, kinds=None, task_id=None):
        if task_id is not None and (type(task_id) is not int or task_id < 1):
            raise ValueError("invalid_claim_task_id")
        if kinds is not None and (
            not kinds or any(kind not in ("listing", "detail") for kind in kinds)
        ):
            raise ValueError("invalid_task_kinds")
        now = time.time() if now is None else now
        self.db.execute("BEGIN IMMEDIATE")
        try:
            condition = (
                "" if kinds is None else " AND kind IN (" + ",".join("?" for _ in kinds) + ")"
            )
            if task_id is not None:
                condition += " AND id=?"
            row = self.db.execute(
                "SELECT * FROM tasks WHERE run_id=? AND status='pending' AND ready_at<=?"
                + condition
                + " ORDER BY (kind='listing') DESC,id LIMIT 1",
                (run_id, now, *(kinds or ()), *((task_id,) if task_id is not None else ())),
            ).fetchone()
            if row:
                self.db.execute(
                    "UPDATE tasks SET status='running',owner=?,attempts=attempts+1 WHERE id=?",
                    (owner, row["id"]),
                )
                row = dict(
                    self.db.execute("SELECT * FROM tasks WHERE id=?", (row["id"],)).fetchone()
                )
            self.db.commit()
            return row
        except BaseException:
            self.db.rollback()
            raise

    def _owned(self, task):
        row = self.db.execute(
            "SELECT t.*,r.platform FROM tasks t JOIN runs r ON r.id=t.run_id WHERE t.id=? AND t.status='running' AND t.owner=?",
            (task["id"], task["owner"]),
        ).fetchone()
        if not row:
            raise LostClaim("Task is not claimed by this worker")
        return row

    def kept(self, kind, body):
        """What the responses table holds for a body of this task kind."""
        if self.keep_bodies is None:
            return body
        if kind in self.keep_bodies:
            return pack(body)
        return b""

    @telemetry.committed
    def finish(self, task, page, body, *, status_code=200, follow=True):
        if not page.complete:
            raise ParseError("Adapter reported an incomplete response")
        now = time.time()
        with self.db:
            row = self._owned(task)
            self.db.execute(
                "INSERT OR REPLACE INTO responses VALUES(?,?,?,?,?)",
                (
                    task["id"],
                    now,
                    status_code,
                    sha256(body).hexdigest(),
                    self.kept(row["kind"], body),
                ),
            )
            if self.keep_bodies is not None and row["kind"] in self.keep_bodies:
                # Raw pages are not an archive (Ars, 2026-12-05): a run keeps only its latest
                # done body, the one a restart resumes from. Failed pages keep theirs.
                self.db.execute(
                    "UPDATE responses SET body=X'' WHERE length(body)>0 AND task_id IN "
                    "(SELECT id FROM tasks WHERE run_id=? AND kind=? AND status='done' AND id<>?)",
                    (row["run_id"], row["kind"], task["id"]),
                )
            for record in page.records:
                if not record.id or not record.title or not record.url:
                    raise ParseError("Record requires ID, title and URL")
                snapshot = dict(asdict(record), capture_kind=row["kind"])
                data = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
                # Listing cards must not overwrite a previously fetched detail.
                self.db.execute(
                    """INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(platform,kind,record_id) DO UPDATE SET
                    title=excluded.title,url=excluded.url,
                    description=CASE WHEN json_extract(records.data_json,'$.capture_kind')='detail'
                        AND json_extract(excluded.data_json,'$.capture_kind')='listing'
                        THEN records.description ELSE excluded.description END,
                    published_at=COALESCE(excluded.published_at,records.published_at),
                    last_seen_at=excluded.last_seen_at,
                    data_json=CASE WHEN json_extract(records.data_json,'$.capture_kind')='detail'
                        AND json_extract(excluded.data_json,'$.capture_kind')='listing'
                        THEN records.data_json ELSE excluded.data_json END""",
                    (
                        row["platform"],
                        record.kind,
                        record.id,
                        record.title,
                        record.url,
                        record.description,
                        record.published_at,
                        now,
                        now,
                        data,
                    ),
                )
                self.db.execute(
                    "INSERT OR REPLACE INTO observations VALUES(?,?,?,?,?)",
                    (task["id"], row["platform"], record.kind, record.id, data),
                )
            if follow:
                for request in page.followups:
                    if request.url == task["url"] and request.kind == task["kind"]:
                        raise ParseError("Pagination points to the same request")
                    previous = self.db.execute(
                        "SELECT status FROM tasks WHERE run_id=? AND url=? AND kind=?",
                        (task["run_id"], request.url, request.kind),
                    ).fetchone()
                    if previous and previous["status"] == "done" and request.kind == "listing":
                        raise ParseError("Pagination loop detected")
                    self.db.execute(
                        "INSERT OR IGNORE INTO tasks(run_id,url,kind) VALUES(?,?,?)",
                        (task["run_id"], request.url, request.kind),
                    )
            self.db.execute(
                "UPDATE tasks SET status='done',owner=NULL,error=NULL WHERE id=?",
                (task["id"],),
            )
            self.db.execute("UPDATE runs SET updated_at=? WHERE id=?", (now, task["run_id"]))

    @telemetry.failed_task
    def fail(self, task, message, *, gone=False, body=None, status_code=0):
        with self.db:
            row = self._owned(task)
            final = gone or status_code in GONE_STATUSES or given_up(row["attempts"])
            status = "failed" if final else "pending"
            self.db.execute(
                "UPDATE tasks SET status=?,error=?,owner=NULL,ready_at=? WHERE id=?",
                (status, message[:500], time.time() + retry_pause(row["attempts"]), task["id"]),
            )
            if body is not None:
                self.db.execute(
                    "INSERT OR REPLACE INTO responses VALUES(?,?,?,?,?)",
                    (
                        task["id"],
                        time.time(),
                        status_code,
                        sha256(body).hexdigest(),
                        self.kept(row["kind"], body),
                    ),
                )

    def defer_maintenance(self, task, *, ready_at):
        """Return a pre-HTTP claim without consuming an ordinary attempt."""
        if type(ready_at) not in (int, float) or not math.isfinite(ready_at):
            raise ValueError("invalid_maintenance_ready_at")
        with self.db:
            changed = self.db.execute(
                "UPDATE tasks SET status='pending',owner=NULL,"
                "attempts=attempts-1,ready_at=max(ready_at,?) "
                "WHERE id=? AND status='running' AND owner=? AND attempts=? AND attempts>0",
                (ready_at, task["id"], task["owner"], task["attempts"]),
            )
            if changed.rowcount != 1:
                raise LostClaim("Task claim changed before maintenance handoff")

    def release(self, owner):
        with self.db:
            self.db.execute(
                "UPDATE tasks SET status='pending',owner=NULL WHERE status='running' AND owner=?",
                (owner,),
            )

    def summary(self, run_id):
        with self.db:
            run = dict(self.db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            counts = {
                r[0]: r[1]
                for r in self.db.execute(
                    "SELECT status,COUNT(*) FROM tasks WHERE run_id=? GROUP BY status", (run_id,)
                )
            }
            status = "pending" if counts.get("pending") or counts.get("running") else "complete"
            self.db.execute(
                "UPDATE runs SET status=?,updated_at=? WHERE id=?", (status, time.time(), run_id)
            )
            run.update(status=status, tasks=counts)
            run["records"] = self.db.execute(
                "SELECT COUNT(*) FROM records WHERE platform=?", (run["platform"],)
            ).fetchone()[0]
            run["observed_records"] = self.db.execute(
                "SELECT COUNT(DISTINCT observations.kind || char(0) || record_id) FROM observations JOIN tasks ON tasks.id=observations.task_id WHERE run_id=?",
                (run_id,),
            ).fetchone()[0]
            run["errors"] = [
                dict(r)
                for r in self.db.execute(
                    "SELECT url,status,error FROM tasks WHERE run_id=? AND error IS NOT NULL",
                    (run_id,),
                )
            ]
            return run
