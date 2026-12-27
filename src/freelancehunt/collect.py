"""Freelancehunt collector: what Freelancehunt's pages need from the shared collector.

One database (freelancehunt.sqlite, layout of storage) holds the results and the queue.
- the first page of the API projects feed is read every FEED_POLL seconds; it gives every new
  project with its facts and leads to its page, its employer and the next feed page;
- a project page (bids, attachments) is read again every PROJECT_REFRESH while it accepts
  bids, then no more; it leads to the employer and every bidder;
- a profile leads to the first page of its reviews and (a freelancer) to its portfolio works;
  a reviews page to the next one; profiles and reviews are read again weekly, works monthly;
- attachments and portfolio files go to the media workers: downloads/freelancehunt/
  <sha256>.<ext> beside the databases (issue #101), noted in files.

    python -X utf8 -B run.py --module freelancehunt.collect --workers 4
"""

from collector import platform_cli as collector_cli
from collector.site import DAY, NEVER, Follow, Site
from collector.paths import FREELANCEHUNT_DATA, FREELANCEHUNT_DB, FREELANCEHUNT_FILES
from . import fetch, kinds
from .db import places, rules
from .db.core import prepare
from .kinds import work
from .urls import FEED, canonical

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


def follow(kind, data, created):
    """Every page the kind leads to; the next feed page also when it was given up or gone: the
    feed grows and shrinks, and a lost feed page would hide 50 projects at every pass."""
    leads = list(kind.leads_to(data))
    if kind.kind != "feed" or not data["next_url"]:
        return Follow(add=leads)
    return Follow(add=leads, revive=[data["next_url"]])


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
        integrity=rules,
        kinds=kinds,
        seeds=(FEED,),
        order=ORDER,
        refresh=refresh,
        page=page,
        queue_url=queue_url,
        follow=follow,
        media_wanted=media_wanted,
        media=media,
        places=places.places,
    )


def main(argv=None):
    return collector_cli.main(
        site(),
        argv,
        description=__doc__,
        database=FREELANCEHUNT_DB,
        directory=FREELANCEHUNT_DATA / "collect",
        workers=4,
        files=FREELANCEHUNT_FILES,
        media_workers=1,
    )


if __name__ == "__main__":
    raise SystemExit(main())
