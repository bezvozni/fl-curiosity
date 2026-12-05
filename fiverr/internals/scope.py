"""Persist category authorization over the existing Fiverr queue and response graph."""

import hashlib
import json
import time
from urllib.parse import urlsplit

from ...model import Request
from ...store import Store
from ...transport import validate_url
from .. import parser


def _validate_request(url, kind):
    if kind not in ("listing", "detail"):
        raise ValueError("invalid_scope_task_kind")
    if (
        not isinstance(url, str)
        or not url
        or any(ord(character) <= 32 or ord(character) == 127 for character in url)
        or "#" in url
    ):
        raise ValueError("invalid_scope_task_url")
    parts = urlsplit(url)
    if parts.username is not None or parts.password is not None:
        raise ValueError("invalid_scope_task_url")
    validate_url(url, parser.DOMAINS)
    return url


def validate_categories(categories):
    """Keep native category URLs exact while removing ordered duplicate selections."""
    if categories is None:
        return None
    if not isinstance(categories, (list, tuple)) or not categories:
        raise ValueError("invalid_scope_categories")
    selected = []
    for url in categories:
        _validate_request(url, "listing")
        parser.category_path(urlsplit(url).path)
        if url not in selected:
            selected.append(url)
    return tuple(selected)


def existing_detail_task(db, url, gig_id=None):
    """Resolve known URL aliases of one gig without merging independent acquisitions."""
    row = db.execute(
        "SELECT t.id FROM tasks t JOIN runs r ON r.id=t.run_id "
        "WHERE r.platform=? AND r.mode='live' AND t.kind='detail' "
        "AND (t.url=? OR (? IS NOT NULL AND t.url IN ("
        "SELECT json_extract(o.data_json,'$.url') FROM observations o "
        "WHERE o.platform=? AND o.kind='gig' AND o.record_id=?))) "
        "ORDER BY (t.status='done') DESC,(t.status='pending') DESC,"
        "(t.status='running') DESC,t.id LIMIT 1",
        (parser.NAME, url, gig_id, parser.NAME, gig_id),
    ).fetchone()
    return row[0] if row is not None else None


class ScopedStore(Store):
    """Constrain task selection while retaining the normal claim transaction.

    Only listing bodies are kept (compressed) by default: the directory, rankings and scope
    re-read them. A detail body is handed to on_finish while it is still in memory, and a
    failed task's body to on_fail; neither is stored in the queue. The follow-ups of every
    finished page are kept in fiverr_task_followups, so the scope does not need the body.
    """

    scope = None
    on_finish = None  # on_finish(task, page, body, status_code) after the task is done
    on_fail = None  # on_fail(task, message, body, status_code) after the task failed

    def __init__(self, path, *, keep_bodies=("listing",)):
        super().__init__(path, keep_bodies=keep_bodies)
        with self.db:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS fiverr_task_followups("
                "task_id INTEGER NOT NULL REFERENCES tasks,position INTEGER NOT NULL,"
                "url TEXT NOT NULL,kind TEXT NOT NULL,gig_id TEXT,PRIMARY KEY(task_id,position))"
            )

    def finish(self, task, page, body, *, status_code=200, follow=True):
        super().finish(task, page, body, status_code=status_code, follow=follow)
        if body and not self.kept(task["kind"], body):
            # All the page's follow-ups, before any selection policy shortened page.followups:
            # the scope links shared details through them.
            try:
                full = parser.parse(body, task["url"], task["kind"])
            except ValueError:
                full = page  # the adapter accepted this body; its own page is the best we have
            gig_ids = {record.url: record.id for record in full.records if record.kind == "gig"}
            with self.db:
                self.db.execute("DELETE FROM fiverr_task_followups WHERE task_id=?", (task["id"],))
                self.db.executemany(
                    "INSERT INTO fiverr_task_followups VALUES(?,?,?,?,?)",
                    (
                        (task["id"], index, request.url, request.kind, gig_ids.get(request.url))
                        for index, request in enumerate(full.followups)
                    ),
                )
        if self.on_finish is not None:
            self.on_finish(task, page, body, status_code)

    def fail(self, task, message, *, blocked=False, permanent=False, body=None, status_code=0):
        super().fail(
            task,
            message,
            blocked=blocked,
            permanent=permanent,
            body=body,
            status_code=status_code,
        )
        if self.on_fail is not None and body:
            self.on_fail(task, message, body, status_code)

    def followups(self, task_id):
        """The saved follow-ups of a finished page and the gig id each one names, if any."""
        rows = self.db.execute(
            "SELECT url,kind,gig_id FROM fiverr_task_followups WHERE task_id=? ORDER BY position",
            (task_id,),
        ).fetchall()
        return [(Request(row[0], row[1]), row[2]) for row in rows]

    def claim(self, run_id, owner, *, seconds=120, now=None, kinds=None, task_id=None):
        if self.scope is None:
            return super().claim(
                run_id, owner, seconds=seconds, now=now, kinds=kinds, task_id=task_id
            )
        now = time.time() if now is None else now
        selected = self.scope.select_task(run_id, kinds=kinds, now=now, task_id=task_id)
        if selected is None:
            return None
        return super().claim(run_id, owner, seconds=seconds, now=now, kinds=kinds, task_id=selected)


class CategoryScope:
    """Authorize selected roots and only their explicit transitive saved followups."""

    def __init__(self, store, categories, collection_id, *, root_run_ids=None):
        self.store = store
        self.db = store.db
        self.categories = validate_categories(categories)
        if self.categories is None:
            raise ValueError("scope_categories_required")
        self.category_paths = tuple(
            parser.category_path(urlsplit(url).path) for url in self.categories
        )
        if not isinstance(collection_id, str) or not collection_id:
            raise ValueError("invalid_scope_collection_id")
        self.collection_id = collection_id
        encoded = json.dumps(self.categories, ensure_ascii=False, separators=(",", ":"))
        self.scope_id = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        roots = self._resolve_roots(root_run_ids)
        statements = (
            "CREATE TABLE IF NOT EXISTS fiverr_category_scopes("
            "scope_id TEXT PRIMARY KEY,collection_id TEXT NOT NULL,categories_json TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS fiverr_category_scope_roots("
            "scope_id TEXT NOT NULL REFERENCES fiverr_category_scopes,"
            "run_id TEXT NOT NULL REFERENCES runs,PRIMARY KEY(scope_id,run_id))",
            "CREATE TABLE IF NOT EXISTS fiverr_category_scope_tasks("
            "scope_id TEXT NOT NULL REFERENCES fiverr_category_scopes,"
            "task_id INTEGER NOT NULL REFERENCES tasks,PRIMARY KEY(scope_id,task_id))",
            "CREATE TABLE IF NOT EXISTS fiverr_category_scope_links("
            "scope_id TEXT NOT NULL REFERENCES fiverr_category_scopes,"
            "parent_task_id INTEGER NOT NULL REFERENCES tasks,"
            "child_task_id INTEGER NOT NULL REFERENCES tasks,"
            "PRIMARY KEY(scope_id,parent_task_id,child_task_id))",
            "CREATE TABLE IF NOT EXISTS fiverr_category_scope_expansions("
            "scope_id TEXT NOT NULL REFERENCES fiverr_category_scopes,"
            "task_id INTEGER NOT NULL REFERENCES tasks,response_sha256 TEXT NOT NULL,"
            "PRIMARY KEY(scope_id,task_id))",
        )
        with self.db:
            for statement in statements:
                self.db.execute(statement)
            previous = self.db.execute(
                "SELECT collection_id,categories_json FROM fiverr_category_scopes WHERE scope_id=?",
                (self.scope_id,),
            ).fetchone()
            if previous is not None and tuple(previous) != (collection_id, encoded):
                raise ValueError("scope_identity_mismatch")
            if previous is None:
                self.db.execute(
                    "INSERT INTO fiverr_category_scopes VALUES(?,?,?)",
                    (self.scope_id, collection_id, encoded),
                )
                self.db.executemany(
                    "INSERT INTO fiverr_category_scope_roots VALUES(?,?)",
                    ((self.scope_id, run_id) for run_id in roots),
                )
            else:
                existing = {
                    row[0]
                    for row in self.db.execute(
                        "SELECT run_id FROM fiverr_category_scope_roots WHERE scope_id=?",
                        (self.scope_id,),
                    )
                }
                if existing != set(roots):
                    raise ValueError("scope_roots_mismatch")
        self.sync()

    def _resolve_roots(self, root_run_ids):
        if root_run_ids is not None:
            if not isinstance(root_run_ids, (list, tuple)) or not root_run_ids:
                raise ValueError("invalid_scope_roots")
            roots, sources = [], set()
            for run_id in root_run_ids:
                if not isinstance(run_id, str) or not run_id:
                    raise ValueError("invalid_scope_roots")
                row = self.db.execute(
                    "SELECT source,platform,mode FROM runs WHERE id=?", (run_id,)
                ).fetchone()
                if (
                    row is None
                    or row[0] not in self.categories
                    or row[1] != parser.NAME
                    or row[2] != "live"
                ):
                    raise ValueError("unknown_scope_category")
                sources.add(row[0])
                if run_id not in roots:
                    roots.append(run_id)
            if sources != set(self.categories):
                raise ValueError("unknown_scope_category")
            return roots
        roots = []
        for category in self.categories:
            rows = self.db.execute(
                "SELECT id FROM runs WHERE platform=? AND mode='live' AND source=? ORDER BY rowid",
                (parser.NAME, category),
            ).fetchall()
            if not rows:
                raise ValueError("unknown_scope_category")
            roots.extend(row[0] for row in rows)
        return roots

    def _seed_roots(self):
        rows = self.db.execute(
            "SELECT t.id,t.url,t.kind FROM tasks t JOIN fiverr_category_scope_roots r "
            "ON r.run_id=t.run_id WHERE r.scope_id=?",
            (self.scope_id,),
        ).fetchall()
        with self.db:
            for task_id, url, kind in rows:
                _validate_request(url, kind)
                if kind == "listing" and not self._listing_allowed(url):
                    raise ValueError("scope_root_listing_outside_categories")
                self.db.execute(
                    "INSERT OR IGNORE INTO fiverr_category_scope_tasks VALUES(?,?)",
                    (self.scope_id, task_id),
                )

    def _listing_allowed(self, url):
        try:
            path = parser.category_path(urlsplit(url).path)
        except ValueError:
            return False
        return any(path == root or path.startswith(root + "/") for root in self.category_paths)

    def _followup_task(self, parent_run_id, request, gig_id=None):
        if request.kind == "detail":
            previous = existing_detail_task(self.db, request.url, gig_id)
            if previous is not None:
                return previous
        self.db.execute(
            "INSERT OR IGNORE INTO tasks(run_id,url,kind) VALUES(?,?,?)",
            (parent_run_id, request.url, request.kind),
        )
        return self.db.execute(
            "SELECT id FROM tasks WHERE run_id=? AND url=? AND kind=?",
            (parent_run_id, request.url, request.kind),
        ).fetchone()[0]

    def sync(self):
        """Rebuild authorization from saved responses without fetching or copying captures."""
        self._seed_roots()
        while True:
            rows = self.db.execute(
                "SELECT t.id,t.run_id,t.url,t.kind,r.body,r.sha256,e.response_sha256 "
                "FROM fiverr_category_scope_tasks s JOIN tasks t ON t.id=s.task_id "
                "JOIN responses r ON r.task_id=t.id LEFT JOIN fiverr_category_scope_expansions e "
                "ON e.scope_id=s.scope_id AND e.task_id=t.id "
                "WHERE s.scope_id=? AND t.status='done' "
                "AND (e.response_sha256 IS NULL OR e.response_sha256!=r.sha256) "
                "ORDER BY t.id LIMIT 256",
                (self.scope_id,),
            ).fetchall()
            if not rows:
                return
            for task_id, run_id, url, kind, body, digest, previous in rows:
                _validate_request(url, kind)
                if previous is not None:
                    raise ValueError("scope_saved_response_changed")
                if body:
                    if hashlib.sha256(body).hexdigest() != digest:
                        raise ValueError("scope_saved_response_hash_mismatch")
                    page = parser.parse(body, url, kind)
                    if not page.complete:
                        raise ValueError("scope_saved_response_incomplete")
                    gig_ids = {
                        record.url: record.id for record in page.records if record.kind == "gig"
                    }
                    found = [(request, gig_ids.get(request.url)) for request in page.followups]
                else:
                    # The body was not kept; its follow-ups were saved when it was finished.
                    found = self.store.followups(task_id)
                followups = []
                for request, gig_id in found:
                    _validate_request(getattr(request, "url", None), getattr(request, "kind", None))
                    if request.kind == "listing" and not self._listing_allowed(request.url):
                        continue
                    followups.append((request, gig_id))
                with self.db:
                    for request, gig_id in followups:
                        child = self._followup_task(run_id, request, gig_id)
                        self.db.execute(
                            "INSERT OR IGNORE INTO fiverr_category_scope_tasks VALUES(?,?)",
                            (self.scope_id, child),
                        )
                        self.db.execute(
                            "INSERT OR IGNORE INTO fiverr_category_scope_links VALUES(?,?,?)",
                            (self.scope_id, task_id, child),
                        )
                    self.db.execute(
                        "INSERT INTO fiverr_category_scope_expansions VALUES(?,?,?)",
                        (self.scope_id, task_id, digest),
                    )

    def pending(self):
        return self.db.execute(
            "SELECT COUNT(*) FROM fiverr_category_scope_tasks s JOIN tasks t ON t.id=s.task_id "
            "WHERE s.scope_id=? AND t.status IN ('pending','running')",
            (self.scope_id,),
        ).fetchone()[0]

    def ready(self):
        """Admit due work while allowing already running owners to drain normally."""
        return (
            self.db.execute(
                "SELECT 1 FROM fiverr_category_scope_tasks s JOIN tasks t ON t.id=s.task_id "
                "WHERE s.scope_id=? AND (t.status='running' "
                "OR (t.status='pending' AND t.ready_at<=?)) LIMIT 1",
                (self.scope_id, time.time()),
            ).fetchone()
            is not None
        )

    def next_ready_at(self):
        """Read the earliest pending deadline without syncing or changing its attempt."""
        return self.db.execute(
            "SELECT MIN(t.ready_at) FROM fiverr_category_scope_tasks s "
            "JOIN tasks t ON t.id=s.task_id WHERE s.scope_id=? AND t.status='pending'",
            (self.scope_id,),
        ).fetchone()[0]

    def run_ids(self):
        return [
            row[0]
            for row in self.db.execute(
                "SELECT DISTINCT t.run_id FROM fiverr_category_scope_tasks s "
                "JOIN tasks t ON t.id=s.task_id JOIN runs r ON r.id=t.run_id "
                "WHERE s.scope_id=? AND t.status IN ('pending','running') ORDER BY r.rowid",
                (self.scope_id,),
            )
        ]

    def select_task(self, run_id, kinds=None, now=None, task_id=None):
        if kinds is not None and (
            not kinds or any(kind not in ("listing", "detail") for kind in kinds)
        ):
            raise ValueError("invalid_task_kinds")
        if task_id is not None and (type(task_id) is not int or task_id < 1):
            raise ValueError("invalid_claim_task_id")
        now = time.time() if now is None else now
        condition, parameters = "", [self.scope_id, run_id, now, now]
        if kinds is not None:
            condition += " AND t.kind IN (" + ",".join("?" for _ in kinds) + ")"
            parameters.extend(kinds)
        if task_id is not None:
            condition += " AND t.id=?"
            parameters.append(task_id)
        row = self.db.execute(
            "SELECT t.id,t.url,t.kind FROM fiverr_category_scope_tasks s "
            "JOIN tasks t ON t.id=s.task_id WHERE s.scope_id=? AND t.run_id=? "
            "AND ((t.status='pending' AND t.ready_at<=?) "
            "OR (t.status='running' AND t.lease_until<=?))"
            + condition
            + " ORDER BY (t.kind='listing') DESC,t.id LIMIT 1",
            parameters,
        ).fetchone()
        if row is None:
            return None
        _validate_request(row[1], row[2])
        return row[0]

    def observation_ids(self):
        return [
            row[0]
            for row in self.db.execute(
                "SELECT o.observation_id FROM details.observations o "
                "JOIN fiverr_category_scope_tasks s "
                "ON s.task_id=json_extract(o.context_json,'$.queue_task_id') "
                "WHERE s.scope_id=? AND o.run_id=? "
                "AND json_type(o.context_json,'$.queue_task_id')='integer' "
                "ORDER BY s.task_id,o.observation_id",
                (self.scope_id, self.collection_id),
            )
        ]
