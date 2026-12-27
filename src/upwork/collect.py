"""Upwork collector: what Upwork's pages need from the shared collector (collector/workers.py).

One database (upwork.sqlite, layout of storage) holds the jobs and the queue. The rules
(a job already in the database is skipped, duplicates need no guard):
- the newest jobs (kinds/head.py, all pages of that search) are read first of all, page 1 again after a floating pause
  (head_pause: speed is not critical, every new job must be collected): half
  the time its jobs took to appear, so a read finds about half a page of new jobs; few new jobs
  make the pause longer (up to HEAD_MAX), many make it shorter;
- every search is walked from its first page down to the time it was covered to by the walk
  before (storage/walk.py, ADR-0019), known jobs or not, so no job is lost however long the
  pause or the time the computer was off, also when it stops in the middle of catching up;
- a search page queues the job page of every job it shows for the first time; the
  first walk of a search goes down to COLLECT_FROM, past jobs its parent has seen (issue #148);
- a search the site pages short of its own total queues finer searches (kinds/search.py:
  splits), and each walks its pages the same way; first pages are read again daily;
- a job page is read when the job is new and once more a week after it was published, to learn how
  it ended: proposals, hires, closed or not (ADR-0022, issue #48); a new page of a kind goes before
  the refreshes of that kind (storage.queue_take).

    python -X utf8 -B run.py --module upwork.collect --workers 8
"""

from datetime import datetime, timezone
from statistics import median
import time

from collector import platform_cli as collector_cli
from collector.site import DAY, NEVER, Follow, Site
from collector.paths import UPWORK_DATA, UPWORK_DB
from collector.storage import transaction
from collector.storage.walk import Page
from . import fetch, kinds
from .db import rules
from .db.core import prepare
from .kinds.head import SOURCE
from .kinds.search import PER_PAGE, RESULT_LIMIT

# The floating pause of the newest jobs page: never shorter than HEAD_MIN, never longer than
# HEAD_MAX: one page of an older listing (ADR-0021) once stretched it to three hours (issue #36).
# HEAD_POLL when the page names fewer than two publication times.
HEAD_MIN = 60
HEAD_MAX = 1800
HEAD_POLL = 300
# The first walk of a search ends at jobs published before this: the owner collects from
# 27.12.2026 (Kyiv time) and leaves the outage before it alone (issue #28).
COLLECT_FROM = "2026-12-26T22:00:00+00:00"
# A job page is read for the second and last time this long after the job was published.
READ_AGAIN = 7 * DAY
# The newest jobs (every page of that search) first, then job pages, then the rest of the searches.
ORDER = ("head", "job", "search")


def head_pause(data):
    """Seconds until the newest jobs page is read again: half the time its jobs took to appear.

    A page of n jobs published one gap apart tells the rate of new jobs; after half the page's
    gaps about half a page is new. The gap is the median one between neighbouring publication
    times: the recency page sometimes carries a job published hours or days before the rest
    (issue #162), and the whole span would stretch the pause to hours. Missed jobs are not the
    price of a long pause: the next pages are read down to the time covered before (walk).
    """
    times = []
    for card in data.get("cards", []):
        if card.get("published_at"):
            times.append(datetime.fromisoformat(card["published_at"].replace("Z", "+00:00")))
    if len(times) < 2:
        return HEAD_POLL
    times.sort()
    gap = median((b - a).total_seconds() for a, b in zip(times, times[1:]))
    return min(max(gap * (len(times) - 1) / 2, HEAD_MIN), HEAD_MAX)


def job_pause(data):
    """Seconds until a job page is read again: once, a week after publication; else never."""
    if data["availability"] != "available":
        return NEVER
    job = (data["data"].get("server_detail") or {}).get("job") or {}
    published = job.get("publishTime") or data["published_at"]
    if not published:
        return NEVER
    moment = datetime.fromisoformat(published.replace("Z", "+00:00"))
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    left = moment.timestamp() + READ_AGAIN - time.time()
    return left if left > 0 else NEVER


# Open jobs read before their second reading was due and queued for never (the rule before
# ADR-0022) get it. Jobs published before COLLECT_FROM are left alone.
SECOND_READING = """
SELECT CAST(strftime('%s', j.published_at) AS REAL) + :week AS due, q.url
FROM job_current AS j CROSS JOIN queue AS q ON q.url = 'https://www.upwork.com/jobs/' || j.job_id
WHERE j.availability='available' AND j.published_at >= :start
  AND q.kind='job' AND q.status='done' AND q.ready_at > :never
  AND CAST(strftime('%s', q.done_at) AS REAL) < due
"""


def prepare_jobs(database):
    prepare(database)
    with transaction(database) as db:
        limits = {"week": READ_AGAIN, "start": COLLECT_FROM, "never": time.time() + NEVER / 2}
        due = db.execute(SECOND_READING, limits).fetchall()
        db.executemany("UPDATE queue SET ready_at=? WHERE url=?", due)


def refresh(kind, data):
    if kind == "head":
        return head_pause(data) if data.get("page", 1) == 1 else NEVER
    if kind == "search":
        return DAY if data["page"] == 1 else NEVER
    if kind == "job":
        return job_pause(data)
    return NEVER


def follow(kind, data, created):
    if kind.kind == "job":
        return Follow()
    new = {key for name, key in created if name == "job"}
    # A finer search given up would hide its whole category: it starts again.
    return Follow(
        add=[card["url"] for card in data["cards"] if card["job_id"] in new],
        revive=list(data.get("splits", [])),
    )


def walk(kind, data, created):
    """The search page as a step of its walk down to the time covered before (ADR-0019)."""
    if kind == "job" or f"per_page={PER_PAGE}" not in data["search_url"]:
        return None  # searches of 10 jobs a page, queued before issue #148, have a 50 twin
    shown = data["page"] * (data["per_page"] or 0)
    return Page(
        listing=data["search_url"],
        first=data["page"] == 1,
        times=tuple(card["published_at"] for card in data["cards"] if card["published_at"]),
        new=any(name == "job" for name, _ in created),
        # Upwork pages a search up to RESULT_LIMIT jobs.
        next_url=data.get("next_url") if shown < RESULT_LIMIT else None,
        start=COLLECT_FROM,
        cut=not data.get("splits") and (data["total"] or 0) > shown,
        # A page without jobs is past the end of what the site showed here: a part, if any.
        total=data["total"] if data["cards"] else 0,
    )


def site(page=fetch.get):
    return Site(
        name="upwork",
        prepare=prepare_jobs,
        integrity=rules,
        kinds=kinds,
        seeds=(SOURCE,),
        order=ORDER,
        refresh=refresh,
        page=page,
        follow=follow,
        walk=walk,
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
