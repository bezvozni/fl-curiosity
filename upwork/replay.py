"""Build the Upwork v2 database from an archive of fetched pages, without any request.

The collectors keep every fetched page in their queue database (tasks + responses):
upwork-orders.sqlite in the earnings root holds the fresh-jobs watch and job details.
Replay runs each successful response, oldest first, through the current kinds/ parse and
save, so a new database version is filled from the archive and a parser fix is checked on
real pages before a collector uses it. Pages of no known kind are counted as skipped; a
page that no longer parses is counted as failed with its error, and the rest go on.

    python -X utf8 -B run.py --module fl_curiosity.runs.upwork_replay --limit 1000
"""

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from ..model import BlockedError, ParseError
from ..store import unpack
from .db.core import prepare, transaction
from .kinds import BY_KIND, kind_of

# Sorting only ids and times: the archive is tens of GB, bodies are read one by one.
ORDER = """
SELECT task_id, fetched_at FROM responses
WHERE status_code BETWEEN 200 AND 299
ORDER BY fetched_at, task_id
"""
PAGE = "SELECT t.url, t.kind, r.body FROM tasks t JOIN responses r ON r.task_id=t.id WHERE t.id=?"
BATCH = 200


def observed(fetched_at):
    return datetime.fromtimestamp(fetched_at, timezone.utc).isoformat()


def pages(queue):
    """(task id, url, task kind, observed_at, body) from a queue database, read-only."""
    source = sqlite3.connect(Path(queue).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        for task_id, fetched_at in source.execute(ORDER).fetchall():
            url, task, body = source.execute(PAGE, (task_id,)).fetchone()
            yield task_id, url, task, observed(fetched_at), unpack(body)
    finally:
        source.close()


def replay(archive, database, *, kinds=None, limit=None):
    """Parse and save archived pages into database; returns counts and the first errors."""
    prepare(database)
    report = {"saved": Counter(), "failed": Counter(), "skipped": 0, "errors": []}
    batch = []

    def flush():
        with transaction(database) as db:
            for kind, data, at in batch:
                kind.save(db, data, at)
                report["saved"][kind.kind] += 1
        batch.clear()

    for count, (task_id, url, task, at, body) in enumerate(archive):
        if limit is not None and count >= limit:
            break
        kind = kind_of(url, task)
        # Empty bodies: pages the queue did not keep (job pages since Store(keep_bodies)).
        if kind is None or not body or (kinds and kind.kind not in kinds):
            report["skipped"] += 1
            continue
        try:
            data = kind.parse(body, url)
        except (ParseError, BlockedError, ValueError) as error:
            report["failed"][kind.kind] += 1
            if len(report["errors"]) < 50:
                report["errors"].append(
                    {"task_id": task_id, "kind": kind.kind, "url": url, "error": str(error)}
                )
            continue
        batch.append((kind, data, at))
        if len(batch) >= BATCH:
            flush()
    if batch:
        flush()
    return {
        "saved": dict(report["saved"]),
        "failed": dict(report["failed"]),
        "skipped": report["skipped"],
        "errors": report["errors"],
        "kinds": sorted(BY_KIND),
    }


def main(argv=None):
    import argparse
    import json

    from ..paths import UPWORK_ORDERS_DB, UPWORK_V2_DB

    cli = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    cli.add_argument("--queue", type=Path, default=UPWORK_ORDERS_DB)
    cli.add_argument("--db", type=Path, default=UPWORK_V2_DB)
    cli.add_argument("--kind", action="append", choices=sorted(BY_KIND))
    cli.add_argument("--limit", type=int)
    args = cli.parse_args(argv)
    if not args.queue.is_file():
        cli.error(f"no queue database: {args.queue}")
    result = replay(pages(args.queue), args.db, kinds=args.kind, limit=args.limit)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if not result["failed"] else 1
