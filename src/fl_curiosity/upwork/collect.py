"""Upwork collector: what Upwork's pages need from the shared collector (collection/collector.py).

One database (upwork.sqlite, layout of storage) holds the jobs and the queue. The rules
(Ars, 2026-12-07: a job already in the database is skipped, duplicates need no guard):
- the newest jobs page (kinds/head.py) is read first of all, again after a floating pause
  (head_pause, Ars 2026-12-08: speed is not critical, every new job must be collected): half
  the time its jobs took to appear, so a read finds about half a page of new jobs; few new jobs
  make the pause longer (up to a day), many make it shorter; when its last card is new, its
  next pages are read until a known job (follow), so no job is lost however long the pause;
- a search page queues the job page of every job it shows for the first time; its next page
  is queued once, so the first walk of a search reads all its pages (issue #148: a search
  split late starts on jobs its parent has seen); a read page wakes its next page again only
  when its last (oldest) card was new, because past a known job everything is known on a
  newest-first list; a search split at once leaves its pages to its finer searches;
- a search the site pages short of its own total queues finer searches (kinds/search.py:
  splits), and each walks its pages the same way; first pages are read again daily;
- a job page is read once (Ars, 2026-12-07: only jobs new to the database are collected; issue
  #141 removed the re-reads by age, which took most requests); a new page of a kind goes before
  the refreshes of that kind (storage.queue_take).

    python -X utf8 -B run.py --module fl_curiosity.runs.upwork_collect --workers 8
"""

from datetime import datetime
from statistics import median

from ..collection import cli as collector_cli
from ..collection.site import DAY, NEVER, Follow, Site
from ..paths import UPWORK_DATA, UPWORK_DB
from . import fetch, kinds
from .db import rules
from .db.core import prepare
from .kinds.head import SOURCE

# The floating pause of the newest jobs page: never shorter than HEAD_MIN, never longer than
# a day; HEAD_POLL when the page names fewer than two publication times.
HEAD_MIN = 60
HEAD_POLL = 300
# The newest jobs first, then job pages, then the rest of the searches.
ORDER = ("head", "job", "search")


def head_pause(data):
    """Seconds until the newest jobs page is read again: half the time its jobs took to appear.

    A page of n jobs published one gap apart tells the rate of new jobs; after half the page's
    gaps about half a page is new. The gap is the median one between neighbouring publication
    times: the recency page sometimes carries a job published hours or days before the rest
    (issue #162), and the whole span would stretch the pause to hours. Missed jobs are not the
    price of a long pause: the next pages are read while their last card is new (follow).
    """
    times = []
    for card in data.get("cards", []):
        if card.get("published_at"):
            times.append(datetime.fromisoformat(card["published_at"].replace("Z", "+00:00")))
    if len(times) < 2:
        return HEAD_POLL
    times.sort()
    gap = median((b - a).total_seconds() for a, b in zip(times, times[1:]))
    return min(max(gap * (len(times) - 1) / 2, HEAD_MIN), DAY)


def refresh(kind, data):
    if kind == "head":
        return head_pause(data)
    if kind == "search":
        return DAY if data["page"] == 1 else NEVER
    return NEVER


def follow(kind, data, created):
    if kind.kind == "job":
        return Follow()
    new = {key for name, key in created if name == "job"}
    jobs = [card["url"] for card in data["cards"] if card["job_id"] in new]
    splits = list(data.get("splits", []))
    following = Follow(add=jobs + splits)
    following_page = data.get("next_url")
    if following_page and not splits:
        # The first walk of a search reads each of its pages once, known jobs or not: a
        # search split late starts on jobs its parent has seen, and its older pages are the
        # reason it exists (issue #148). A search split at once is covered by its splits.
        following.add.append(following_page)
    if following_page and data["cards"] and data["cards"][-1]["job_id"] in new:
        # A re-read goes on only past a new last card: beyond a known job all is known.
        following.wake.append(following_page)
    return following


def site(page=fetch.get):
    return Site(
        name="upwork",
        prepare=prepare,
        integrity=rules,
        kinds=kinds,
        seeds=(SOURCE,),
        order=ORDER,
        refresh=refresh,
        page=page,
        follow=follow,
    )


def main(argv=None):
    return collector_cli.main(
        site(),
        argv,
        description=__doc__,
        database=UPWORK_DB,
        directory=UPWORK_DATA / "collect",
        workers=8,
    )


if __name__ == "__main__":
    raise SystemExit(main())
