"""A platform's command line: run its collector until killed (or for --max-requests)."""

import argparse
import json
from pathlib import Path

from .collector import Collector, run_forever


def main(site, argv, *, description, database, directory, workers, files=None, media_workers=None):
    """A platform's command line: run its collector until killed (or for --max-requests).

    files and media_workers are given for a platform that downloads files (site.media).
    """
    cli = argparse.ArgumentParser(description=description)
    cli.add_argument("--db", type=Path, default=database)
    cli.add_argument("--directory", type=Path, default=directory)
    if files is not None:
        cli.add_argument("--files", type=Path, default=files, help="downloaded files")
        cli.add_argument("--media-workers", type=int, default=media_workers)
    cli.add_argument("--workers", type=int, default=workers)
    cli.add_argument("--max-requests", type=int)
    args = cli.parse_args(argv)
    media = getattr(args, "media_workers", 0)
    if not 1 <= args.workers <= 64 or not 0 <= media <= 64:
        cli.error("invalid collection limits")
    if args.max_requests is not None and args.max_requests < 1:
        cli.error("invalid --max-requests")
    args.directory.mkdir(parents=True, exist_ok=True)
    collector = Collector(
        site,
        args.db,
        args.directory,
        files=getattr(args, "files", None),
        workers=args.workers,
        media_workers=media,
    )
    result = run_forever(collector, max_requests=args.max_requests)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0
