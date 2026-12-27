"""Walks of newest-first listings that leave no gap after the collector was off (ADR-0019).

A walk reads a listing from its first page down to a publication time, not to a known entry:
after a stop in the middle of catching up, the freshest entries are known and the older ones
are not, so "known" says nothing about what lies below. The table ``walk`` keeps, per listing,
the time down to which it is covered; it moves on only when a walk is over. One walk of a
listing runs at a time; a stopped one goes on from its next page, which by then holds newer
entries, and still ends at the same boundary.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging

from .clock import utc

# A listing read before walks were kept has no boundary: its first walk goes back this far
# before its last read, over the gaps older stops may have left.
BEFORE_WALKS = timedelta(days=14)

log = logging.getLogger("fl_curiosity.collector")


@dataclass(frozen=True)
class Page:
    """One read page of a newest-first listing."""

    listing: str  # the listing's address without the page number
    first: bool  # its first page, where walks begin
    times: tuple  # publication times of its entries, ISO 8601; empty when it names none
    new: bool  # it named an entry the database did not have
    next_url: str | None  # the page below, None at the end of what the site shows
    cut: bool = False  # the site ends here though the listing goes on, nothing finer is queued
    split: bool = False  # finer listings cover this one


def moment(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def reached(page, since):
    """Whether the page lies at or below the boundary.

    A quarter of its entries must: a recency page sometimes carries a few entries published
    days before the rest (issue #162), and those must not end a walk.
    """
    if since is None:
        return False
    if not page.times:
        return not page.new
    times = sorted(map(moment, page.times))
    return times[len(times) // 4] <= since


def running(db, next_url):
    """Whether a walk still has its next page in the queue (not given up, not gone)."""
    if next_url is None:
        return False
    row = db.execute("SELECT status FROM queue WHERE url=?", (next_url,)).fetchone()
    return row is not None and row[0] in ("pending", "done")


def step(db, page, url, now):
    """Move the listing's walk on by this read page; returns the URL to read next, or None.

    Runs in the transaction that saves the page, before the queue marks it done.
    """
    row = db.execute(
        "SELECT covered_at, since_at, newest_at, next_url FROM walk WHERE listing=?",
        (page.listing,),
    ).fetchone()
    covered, since, newest, next_url = row or (None, None, None, None)
    if page.first:
        if running(db, next_url):
            return None  # what came after this walk began is left to the next one
        if next_url is None:  # else a walk whose page was given up begins again
            since = covered
            if row is None:
                last = db.execute("SELECT done_at FROM queue WHERE url=?", (url,)).fetchone()
                if last is not None and last[0] is not None:
                    since = (moment(last[0]) - BEFORE_WALKS).isoformat()
        top = max(map(moment, page.times)) if page.times else utc(now)
        newest = top.isoformat()
    elif url != next_url:
        return None  # not the page this walk waits for
    boundary = None if since is None else moment(since)
    # A listing never read before and split at once is walked by its finer listings.
    over = reached(page, boundary) or (since is None and page.split)
    if not over and page.next_url is None:
        over = True
        if page.cut and since is not None:
            log.warning(
                "listing ends before the walk's boundary %s, older entries are lost: %s",
                since,
                page.listing,
            )
    following = None if over else page.next_url
    db.execute(
        "INSERT INTO walk(listing,covered_at,since_at,newest_at,next_url) VALUES(?,?,?,?,?)"
        " ON CONFLICT(listing) DO UPDATE SET covered_at=excluded.covered_at,"
        " since_at=excluded.since_at, newest_at=excluded.newest_at, next_url=excluded.next_url",
        (
            page.listing,
            newest if over else covered,
            None if over else since,
            None if over else newest,
            following,
        ),
    )
    return following
