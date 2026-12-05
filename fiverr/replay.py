"""Build the v7 database from an archive of fetched pages, without any request.

The catalogue keeps every fetched page in its queue database (tasks + responses). Replay
runs each successful response, oldest first, through the current kinds/ parse and save, so
a new database version is filled from the archive and a parser fix is checked on real pages
before a collector uses it. Pages of no known kind are counted as skipped; a page that no
longer parses is counted as failed with its error, and the rest go on.
"""

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from ..model import BlockedError, ParseError
from .db.core import prepare, transaction
from .kinds import BY_KIND, kind_of

PAGES = """
SELECT t.id, t.url, t.kind, r.fetched_at, r.body
FROM tasks t JOIN responses r ON r.task_id=t.id
WHERE r.status_code BETWEEN 200 AND 299
ORDER BY r.fetched_at, t.id
"""
BATCH = 200


def observed(fetched_at):
    return datetime.fromtimestamp(fetched_at, timezone.utc).isoformat()


def pages(queue):
    """(task id, url, task kind, observed_at, body) from a queue database, read-only."""
    source = sqlite3.connect(Path(queue).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        for task_id, url, task, fetched_at, body in source.execute(PAGES):
            yield task_id, url, task, observed(fetched_at), body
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
        if kind is None or (kinds and kind.kind not in kinds):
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

    from ..paths import FIVERR_DATA, FIVERR_V7_DB

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--queue", type=Path, default=FIVERR_DATA / "catalogue" / "queue.sqlite")
    cli.add_argument("--db", type=Path, default=FIVERR_V7_DB)
    cli.add_argument("--kind", action="append", choices=sorted(BY_KIND))
    cli.add_argument("--limit", type=int)
    args = cli.parse_args(argv)
    if not args.queue.is_file():
        cli.error(f"no queue database: {args.queue}")
    result = replay(pages(args.queue), args.db, kinds=args.kind, limit=args.limit)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0 if not result["failed"] else 1
