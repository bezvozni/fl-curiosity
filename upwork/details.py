"""The Upwork job-page queue: which discovered jobs still need their page, and its counts.

The watch (watch.py) seeds and reads it; the pages themselves are fetched by its workers.
"""

import time

from ..model import ParseError
from . import parser
from ..paths import UPWORK_ORDERS_DB

DEFAULT_DB = UPWORK_ORDERS_DB
NOT_FOUND = frozenset({"HTTP 404", "HTTP 410"})
UNAVAILABLE = NOT_FOUND | {parser.JOB_UNAVAILABLE, parser.JOB_PRIVATE}
STORAGE_ERRORS = frozenset(
    {
        "Error",
        "InterfaceError",
        "DatabaseError",
        "DataError",
        "OperationalError",
        "IntegrityError",
        "InternalError",
        "ProgrammingError",
        "NotSupportedError",
        "LostClaim",
    }
)


def detail_queue(store, identities=None):
    """Seed actual detail URLs, once per ID; no fabricated source/HTTP observation."""
    clause = ""
    values = ()
    if identities is not None:
        values = tuple(dict.fromkeys(identities))
        if not values:
            return [], []
        clause = " AND record_id IN (" + ",".join("?" for _ in values) + ")"
    records = list(
        store.db.execute(
            "SELECT record_id,url FROM records WHERE platform='upwork' AND kind='job' "
            "AND COALESCE(json_extract(data_json,'$.capture_kind'),'listing')!='detail' "
            + clause
            + " ORDER BY first_seen_at DESC,record_id",
            values,
        )
    )
    run_ids = []
    retries = []
    fatal = []
    for identity, url in records:
        actual, canonical = parser.job_link(url)
        if identity != actual:
            raise ParseError("upwork_detail_source_identity_mismatch")
        previous = store.db.execute(
            "SELECT r.id,t.id AS task_id,t.status,t.error,t.ready_at FROM runs r JOIN tasks t ON t.run_id=r.id "
            "WHERE r.platform='upwork' AND r.scope='detail' AND r.mode='live' "
            "AND r.source=? AND t.kind='detail' AND t.url=? ORDER BY r.started_at DESC LIMIT 1",
            (canonical, canonical),
        ).fetchone()
        if previous and previous["error"] in STORAGE_ERRORS:
            fatal.append(dict(id=identity, status=previous["status"], error=previous["error"]))
            continue
        if previous and previous["status"] == "failed":
            continue  # The site said the job is gone (404/410, closed or private).
        if previous and previous["status"] == "pending" and previous["error"] is not None:
            # A failed try waits for its retry pause (store.RETRY_PAUSES).
            if previous["ready_at"] <= time.time():
                retries.append((previous["ready_at"], previous["id"]))
            continue
        run_id = store.start(
            "upwork",
            canonical,
            scope="detail",
            kind="detail",
            run_id=previous["id"] if previous else None,
        )
        run_ids.append(run_id)
    return run_ids + [identity for _, identity in sorted(retries)], fatal


def detail_summary(store):
    counts = dict(
        store.db.execute(
            "SELECT t.status,count(*) FROM tasks t JOIN runs r ON r.id=t.run_id "
            "WHERE r.platform='upwork' AND r.scope='detail' AND t.kind='detail' GROUP BY t.status"
        ).fetchall()
    )
    source_jobs, detailed_jobs, rich_detail_jobs = store.db.execute(
        "SELECT count(*),COALESCE(sum(json_extract(data_json,'$.capture_kind')='detail'),0), "
        "COALESCE(sum(json_extract(data_json,'$.capture_kind')='detail' "
        "AND json_type(data_json,'$.data.normalized')='object'),0) "
        "FROM records WHERE platform='upwork' AND kind='job'"
    ).fetchone()
    not_found = store.db.execute(
        "SELECT count(*) FROM tasks t JOIN runs r ON r.id=t.run_id "
        "WHERE r.platform='upwork' AND r.scope='detail' AND t.kind='detail' "
        "AND t.error IN ('HTTP 404','HTTP 410')"
    ).fetchone()[0]
    unavailable = store.db.execute(
        "SELECT count(*) FROM tasks t JOIN runs r ON r.id=t.run_id "
        "WHERE r.platform='upwork' AND r.scope='detail' AND t.kind='detail' AND t.error IN (?,?)",
        (parser.JOB_UNAVAILABLE, parser.JOB_PRIVATE),
    ).fetchone()[0]
    retrying = store.db.execute(
        "SELECT count(*) FROM tasks t JOIN runs r ON r.id=t.run_id "
        "WHERE r.platform='upwork' AND r.scope='detail' AND t.kind='detail' "
        "AND t.status='pending' AND t.error IS NOT NULL"
    ).fetchone()[0]
    return dict(
        source_jobs=source_jobs,
        detailed_jobs=detailed_jobs,
        rich_detail_jobs=rich_detail_jobs,
        pending_jobs=counts.get("pending", 0) + counts.get("running", 0),
        retrying_jobs=retrying,
        failed_jobs=counts.get("failed", 0),
        not_found_jobs=not_found,
        unavailable_jobs=unavailable,
    )
