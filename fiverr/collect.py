"""Fiverr collector: what Fiverr's pages need from the shared collector (collector.py).

Ars, 2026-12-06: Fiverr keeps one database (fiverr.sqlite, layout of results.py) with the
results, the queue and the list of downloaded media. The workers, queue, incidents and
self-recovery are the shared collector's; this module is Fiverr's Site.

Order and refresh:
- the queue starts from the category directory; the directory leads to every category's own
  page (kinds/category.py), which queues the seller filters and sorts that have gigs by the
  site's own counts (a filter whose gigs are gone waits for the next count; a category page
  given up queues all its filters); listings lead to their next pages and gigs,
  a gig to its seller and portfolio, a seller to its gigs and reviews;
- detail pages go before listings, so what a listing found is saved before the next listing;
- reviews are a newest-first feed (follow): the next page is queued only while every review
  of a page was new, and only the first page is read again (weekly);
- a done page is fetched again once its refresh time (REFRESH) has passed; a URL that is
  already queued is not reset by being found again, so a known gig waits for its refresh;
- media files: the best variant of every gallery and portfolio item goes to the queue as
  kind "media"; media workers download it from the CDN into downloads/fiverr/<sha256>.<ext>
  beside the databases and note it in files; a file is fetched once;

    python -X utf8 -B run.py --module fl_curiosity.fiverr.collect --workers 4
"""

import argparse
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from ..collector import NEVER, Collector, Follow, Site, follow_leads, run_forever
from ..paths import FIVERR_DATA, FIVERR_DB, FIVERR_FILES
from . import fetch, kinds
from .db.core import prepare
from .fetch import MEDIA_HOSTS
from .kinds import category, directory
from .urls import gig_url

DIRECTORY = "https://www.fiverr.com/categories"
DAY = 86400
HOUR = 3600
# How long a done page stays done before it is fetched again.
REFRESH = {
    "directory": 7 * DAY,
    "category": 7 * DAY,
    "listing": 1 * DAY,
    "gig": 7 * DAY,
    "seller": 7 * DAY,
    "reviews": 7 * DAY,
    "portfolio": 30 * DAY,
    "sitemap": 30 * DAY,
}
# The order in which ready pages are taken: what a listing found before the next listing.
ORDER = ("reviews", "portfolio", "seller", "gig", "category", "listing", "directory", "sitemap")
# One media item (a gallery slide, a portfolio attachment) lists several variants of the
# same file; the first field here that the item has is downloaded.
VARIANTS = ("videoSrc", "stream_url", "mediaUrl", "media.original", "src", "media.medium")
ITEM = re.compile(r"^(.*?\.(?:slide|attachment))\.(.+)$")
# Which media of a page are downloaded: the gig's own gallery and work samples, the
# seller's intro video, and portfolio projects from the portfolio API (a gig page shows
# portfolio previews and the seller avatar; those are not taken).
MEDIA_SCOPES = {
    "gig": ("gig_gallery", "delivered_work", "seller_intro_video"),
    "portfolio": ("seller_portfolio",),
}


def queue_url(url):
    """The queue key of a page: gig pages without their tracking query."""
    kind = kinds.kind_of(url)
    if kind is None:
        return None, None
    if kind.kind == "gig":
        url = gig_url(url)
    return url, kind.kind


def refresh(kind, data):
    if kind == "reviews" and data.get("cursor"):
        # A later reviews page is read once: its URL names the review it follows, so a re-read
        # finds nothing new; new reviews come on the first page (issue #141).
        return NEVER
    return REFRESH[kind]


def follow(kind, data, created):
    """Reviews are a newest-first feed: the next page only while every review was new.

    A known review means the rest of the seller's reviews are known too, as on Upwork's job
    list (issue #141). Other pages lead to every URL they name, queued once.
    """
    if kind.kind == "category":
        # A filter that had gigs and now has none waits, with all its pages, until the category
        # is counted again (a little after its refresh) instead of being read every day for
        # nothing; a filter with gigs again is read within its usual day.
        leads = list(kind.leads_to(data))
        rest = {
            url.removesuffix("page=1"): REFRESH["category"] + HOUR for url in category.idle(data)
        }
        due = {url.removesuffix("page=1"): REFRESH["listing"] for url in leads}
        return Follow(add=leads, rest=rest, due=due)
    if kind.kind != "reviews":
        return follow_leads(kind, data, created)
    new = {key for table, key in created if table == "review"}
    saved = [str(review["id"]) for review in data["reviews"] if review["id"] and review["gig_id"]]
    if data["next"] and all(identity in new for identity in saved):
        return Follow(add=[data["next"]])
    return Follow()


def media_wanted(kind, data):
    """The one variant to download of every media item a parsed page of kind references."""
    scopes = MEDIA_SCOPES.get(kind, ())
    references = list(data.get("media_references") or [])
    for project in data.get("projects") or []:
        references.extend(project["data"].get("media_references") or [])
    items = {}
    for reference in references:
        url = reference.get("url")
        if (
            not isinstance(url, str)
            or reference.get("requires_resolution")
            or reference.get("scope") not in scopes
            or urlsplit(url).scheme != "https"
            or urlsplit(url).hostname not in MEDIA_HOSTS
        ):
            continue
        path = reference.get("source_path") or ""
        match = ITEM.match(path)
        item, field = (match.group(1), match.group(2)) if match else (path, path)
        rank = VARIANTS.index(field) if field in VARIANTS else len(VARIANTS)
        key = (reference.get("scope"), reference.get("project_id"), item)
        if key not in items or rank < items[key][0]:
            items[key] = (rank, url)
    return sorted({url for _, url in items.values()})


def instead(kind, url):
    """A category page given up (no counts): its filtered listings are queued all the same."""
    if kind == "category":
        return directory.filtered(url)
    return []


def site(page=fetch.get, media=fetch.media):
    return Site(
        name="fiverr",
        prepare=prepare,
        kinds=kinds,
        seeds=(DIRECTORY,),
        order=ORDER,
        refresh=refresh,
        page=page,
        queue_url=queue_url,
        follow=follow,
        media_wanted=media_wanted,
        media=media,
        instead=instead,
    )


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--db", type=Path, default=FIVERR_DB)
    cli.add_argument("--directory", type=Path, default=FIVERR_DATA / "collect")
    cli.add_argument("--files", type=Path, default=FIVERR_FILES, help="downloaded media")
    cli.add_argument("--workers", type=int, default=4)
    cli.add_argument("--media-workers", type=int, default=2)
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
