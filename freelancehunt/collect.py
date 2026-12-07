"""Freelancehunt collector: what Freelancehunt's pages need from the shared collector.

One database (freelancehunt.sqlite, layout of results.py) holds the results and the queue.
- the first page of the API projects feed is read every FEED_POLL seconds; it gives every new
  project with its facts and leads to its page, its employer and the next feed page;
- a project page (bids, attachments) is read again every PROJECT_REFRESH while it accepts
  bids, then no more; it leads to the employer and every bidder;
- a profile leads to the first page of its reviews and (a freelancer) to its portfolio works;
  a reviews page to the next one; profiles and reviews are read again weekly, works monthly;
- attachments and portfolio files go to the media workers: downloads/freelancehunt/
  <sha256>.<ext> beside the databases (issue #101), noted in files.

    python -X utf8 -B run.py --module fl_curiosity.freelancehunt.collect --workers 4
"""

import argparse
import json
from pathlib import Path

from ..collector import NEVER, Collector, Site, run_forever
from ..paths import FREELANCEHUNT_DATA, FREELANCEHUNT_DB, FREELANCEHUNT_FILES
from . import fetch, kinds
from .db.core import prepare
from .kinds import work
from .urls import FEED, canonical

DAY = 86400
FEED_POLL = 60
FEED_DEEPER = 3600
PROJECT_REFRESH = 6 * 3600
ACCEPTING_BIDS = 11  # project_status: the project accepts bids
REFRESH = {
    "employer": 7 * DAY,
    "freelancer": 7 * DAY,
    "reviews": 7 * DAY,
    "work": 30 * DAY,
}
# New projects first, then their pages, then the people around them.
ORDER = ("feed", "project", "employer", "freelancer", "reviews", "work")


def queue_url(url):
    """The canonical page URL and its kind (no language prefix, no tracking query)."""
    address = canonical(url)
    kind = kinds.kind_of(address) if address else None
    if kind is None:
        return None, None
    return address, kind.kind


def refresh(kind, data):
    if kind == "feed":
        return FEED_POLL if data["page"] == 1 else FEED_DEEPER
    if kind == "project":
        accepting = data["status_id"] in (None, ACCEPTING_BIDS)
        return PROJECT_REFRESH if accepting else NEVER
    return REFRESH[kind]


def media_wanted(kind, data):
    if kind == "project":
        return [item["url"] for item in data["attachments"]]
    if kind == "work":
        return work.files(data)
    return []


def site(page=fetch.get, media=fetch.media):
    return Site(
        name="freelancehunt",
        prepare=prepare,
        kinds=kinds,
        seeds=(FEED,),
        order=ORDER,
        refresh=refresh,
        page=page,
        queue_url=queue_url,
        media_wanted=media_wanted,
        media=media,
    )


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db", type=Path, default=FREELANCEHUNT_DB)
    cli.add_argument("--directory", type=Path, default=FREELANCEHUNT_DATA / "collect")
    cli.add_argument("--files", type=Path, default=FREELANCEHUNT_FILES, help="downloaded files")
    cli.add_argument("--workers", type=int, default=4)
    cli.add_argument("--media-workers", type=int, default=1)
    cli.add_argument("--max-requests", type=int)
    args = cli.parse_args(argv)
    if not 1 <= args.workers <= 64 or not 0 <= args.media_workers <= 64:
        cli.error("invalid collection limits")
    if args.max_requests is not None and args.max_requests < 1:
        cli.error("invalid --max-requests")
    args.directory.mkdir(parents=True, exist_ok=True)
    collector = Collector(
        site(),
        args.db,
        args.directory,
        files=args.files,
        workers=args.workers,
        media_workers=args.media_workers,
    )
    result = run_forever(collector, max_requests=args.max_requests)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
