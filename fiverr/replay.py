"""Write fetched pages to the v7 database: as they arrive, and from an older archive.

save_fetched() saves one page while its body is still in memory; the catalogue calls it for
every finished task, because the queue no longer keeps detail bodies (Ars, 2026-12-05: no
raw pages; a page that misses something is fixed in the parser for the future).

project() reads an archive of pages kept from before, oldest first, through the current
kinds/ parse and save. archive_pages remembers which pages of which archive are done, so
only new ones are parsed; again=True processes every kept page once more. Pages of no known
entity are skipped; a page that does not parse is recorded as failed with its error.
"""

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from ..model import BlockedError, ParseError
from ..store import unpack
from .db.core import prepare, transaction
from .kinds import BY_KIND, kind_of

RESPONSES = """
SELECT r.task_id, r.fetched_at FROM responses r
WHERE r.status_code BETWEEN 200 AND 299 AND length(r.body) > 0
ORDER BY r.fetched_at, r.task_id
"""
PAGE = """
SELECT t.url, t.kind, r.body FROM tasks t JOIN responses r ON r.task_id=t.id WHERE t.id=?
"""
DONE = "SELECT task_id FROM archive_pages WHERE archive=?"
RECORD = """
INSERT INTO archive_pages(archive,task_id,observed_at,kind,outcome,error) VALUES(?,?,?,?,?,?)
ON CONFLICT(archive,task_id) DO UPDATE SET
    observed_at=excluded.observed_at, kind=excluded.kind, outcome=excluded.outcome,
    error=excluded.error
"""
BATCH = 200


def observed(fetched_at):
    return datetime.fromtimestamp(fetched_at, timezone.utc).isoformat()


def archive_name(queue):
    return Path(queue).resolve().as_posix()


def save_fetched(database, archive, task_id, url, task, body, observed_at):
    """Parse and save one fetched page; returns (entity or None, outcome, error)."""
    kind = kind_of(url, task)
    error = None
    data = None
    if kind is not None:
        try:
            data = kind.parse(body, url)
        except (ParseError, BlockedError, ValueError) as failure:
            error = str(failure) or type(failure).__name__
    outcome = "skipped" if kind is None else "failed" if error else "saved"
    with transaction(database) as db:
        if data is not None:
            kind.save(db, data, observed_at)
        db.execute(RECORD, (archive, task_id, observed_at, kind and kind.kind, outcome, error))
    return (kind and kind.kind, outcome, error)


def project(queue, database, *, kinds=None, limit=None, again=False):
    """Parse and save archived pages not yet in database; returns counts and first errors."""
    prepare(database)
    archive = archive_name(queue)
    with transaction(database) as db:
        done = set() if again else {row[0] for row in db.execute(DONE, (archive,))}
    report = {"saved": Counter(), "failed": Counter(), "skipped": 0, "errors": []}
    batch = []

    def flush():
        with transaction(database) as db:
            for task_id, at, kind, data, error in batch:
                if data is not None:
                    kind.save(db, data, at)
                outcome = "skipped" if kind is None else "failed" if error else "saved"
                db.execute(RECORD, (archive, task_id, at, kind and kind.kind, outcome, error))
        batch.clear()

    source = sqlite3.connect(Path(queue).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        pending = [
            (task_id, at)
            for task_id, at in source.execute(RESPONSES).fetchall()
            if task_id not in done
        ]
        if limit is not None:
            pending = pending[:limit]
        for task_id, fetched_at in pending:
            url, task, body = source.execute(PAGE, (task_id,)).fetchone()
            body = unpack(body)
            at = observed(fetched_at)
            kind = kind_of(url, task)
            if kind is None or (kinds and kind.kind not in kinds):
                if kind is None:
                    report["skipped"] += 1
                    batch.append((task_id, at, None, None, None))
                continue
            try:
                batch.append((task_id, at, kind, kind.parse(body, url), None))
                report["saved"][kind.kind] += 1
            except (ParseError, BlockedError, ValueError) as error:
                message = str(error) or type(error).__name__
                batch.append((task_id, at, kind, None, message))
                report["failed"][kind.kind] += 1
                if len(report["errors"]) < 50:
                    report["errors"].append(
                        {"task_id": task_id, "kind": kind.kind, "url": url, "error": message}
                    )
            if len(batch) >= BATCH:
                flush()
        if batch:
            flush()
    finally:
        source.close()
    return {
        "saved": dict(report["saved"]),
        "failed": dict(report["failed"]),
        "skipped": report["skipped"],
        "errors": report["errors"],
        "pages": len(pending),
    }


def main(argv=None):
    import argparse
    import json

    from ..paths import FIVERR_DATA, FIVERR_V7_DB

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--queue", type=Path, default=FIVERR_DATA / "catalogue" / "queue.sqlite")
    cli.add_argument("--db", type=Path, default=FIVERR_V7_DB)
    cli.add_argument("--kind", action="append", choices=sorted(BY_KIND))
    cli.add_argument("--limit", type=int)
    cli.add_argument("--again", action="store_true", help="process pages already in the database")
    args = cli.parse_args(argv)
    if not args.queue.is_file():
        cli.error(f"no queue database: {args.queue}")
    result = project(args.queue, args.db, kinds=args.kind, limit=args.limit, again=args.again)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if not result["failed"] else 1
