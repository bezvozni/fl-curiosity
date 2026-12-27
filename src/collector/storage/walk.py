"""Walks of newest-first listings that leave no gap after the collector was off (ADR-0019).

A walk reads a listing from its first page down to a publication time, not to a known entry:
after a stop in the middle of catching up, the freshest entries are known and the older ones
are not, so "known" says nothing about what lies below. The table ``walk`` keeps, per listing,
the time down to which it is covered; it moves on only when a walk is over. One walk of a
listing runs at a time; a stopped one goes on from its next page, which by then holds newer
entries, and still ends at the same boundary.

The site sometimes answers with a page of an older listing (ADR-0021). Each page must join the
one above it; one that does not is read again later instead of moving or ending the walk.
It also answers with a small part of a listing under the listing's own address (ADR-0023); the
total it names tells such a page.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging

from .clock import utc

# A page that does not join the one above, or shows a part of the listing, is read again this
# many times, after this pause (s); then the listing itself is so and the walk goes on.
REREADS = 20
REREAD_PAUSE = 120
# The hole between two pages that is still ordinary: this many of the page's usual gaps between
# neighbouring entries, and never less than JOIN_MIN.
JOIN_GAPS = 10
JOIN_MIN = timedelta(minutes=10)

# A page naming less than half of the listing's usual total shows a part of it. Listings smaller
# than this change that much on their own.
PART_MIN = 200

log = logging.getLogger("fl_curiosity.collector")


@dataclass(frozen=True)
class Page:
    """One read page of a newest-first listing."""

    listing: str  # the listing's address without the page number
    first: bool  # its first page, where walks begin
    times: tuple  # publication times of its entries, ISO 8601; empty when it names none
    new: bool  # it named an entry the database did not have
    next_url: str | None  # the page below, None at the end of what the site shows
    start: str  # the boundary of the listing's first walk: nothing older is looked for
    cut: bool = False  # the site ends here though the listing goes on, nothing finer is queued
    total: int | None = None  # entries of the listing by the site's own count


def moment(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def reached(page, since):
    """Whether the page lies at or below the boundary.

    A quarter of its entries must: a recency page sometimes carries a few entries published
    days before the rest (issue #162), and those must not end a walk.
    """
    if not page.times:
        return not page.new
    times = sorted(map(moment, page.times))
    return times[len(times) // 4] <= since


def joins_at(page):
    """The page below must have an entry at least this new; None when the page cannot tell.

    The usual gap is taken from the newer three quarters of the page, and the few entries far
    older than the rest (see reached) are not its end.
    """
    times = sorted(map(moment, page.times), reverse=True)
    middle = len(times) - 1 - len(times) // 4
    if middle < 1:
        return None
    hole = max((times[0] - times[middle]) / middle * JOIN_GAPS, JOIN_MIN)
    end = times[middle]
    for time in times[middle + 1 :]:
        if end - time > hole:
            break
        end = time
    return end - hole


def joined(page, bound):
    """Whether the page goes on where the one above it ended."""
    return bound is None or any(moment(time) >= moment(bound) for time in page.times)


def part(total, usual):
    """Whether a listing of this total is only a part of the one with the usual total."""
    return None not in (total, usual) and usual >= PART_MIN and total * 2 < usual


COLUMNS = {
    "joins_at": "TEXT",
    "rereads": "INTEGER NOT NULL DEFAULT 0",
    "total": "INTEGER",
}


def upgrade(db):
    """Add the columns of ADR-0021 and ADR-0023 to a database made before them, once.

    Walks finished before these checks may have ended at a page of an older or partial listing,
    so their boundaries are dropped: each listing is walked down to its start again.
    """
    have = {row[1] for row in db.execute("PRAGMA table_info(walk)").fetchall()}
    missing = [name for name in COLUMNS if name not in have]
    if not missing:
        return
    db.execute("BEGIN IMMEDIATE")
    for name in missing:
        db.execute(f"ALTER TABLE walk ADD COLUMN {name} {COLUMNS[name]}")
    db.execute("UPDATE walk SET covered_at=NULL, since_at=NULL, newest_at=NULL, next_url=NULL")
    db.commit()


def running(db, next_url):
    """Whether a walk still has its next page in the queue (not given up, not gone)."""
    if next_url is None:
        return False
    row = db.execute("SELECT status FROM queue WHERE url=?", (next_url,)).fetchone()
    return row is not None and row[0] in ("pending", "done")


def step(db, page, url, now):
    """Move the listing's walk on by this read page; returns the URL to read next, or None.

    The same URL means the page is to be read again after REREAD_PAUSE. Runs in the
    transaction that saves the page, before the queue marks it done.
    """
    row = db.execute(
        "SELECT covered_at, since_at, newest_at, next_url, joins_at, rereads, total"
        " FROM walk WHERE listing=?",
        (page.listing,),
    ).fetchone()
    covered, since, newest, next_url, bound, rereads, usual = row or (None,) * 5 + (0, None)
    if page.first and running(db, next_url):
        return None  # what came after this walk began is left to the next one
    if not page.first and url != next_url:
        return None  # not the page this walk waits for
    if part(page.total, usual):
        if rereads < REREADS:
            db.execute("UPDATE walk SET rereads=rereads+1 WHERE listing=?", (page.listing,))
            return url
        log.warning(
            "listing of %s entries now has %s after %d more reads, going on: %s",
            usual,
            page.total,
            REREADS,
            url,
        )
    elif part(usual, page.total):
        # What was walked so far was a part of this listing: it begins again from the start.
        covered = next_url = None
        if not page.first:
            db.execute(
                "UPDATE walk SET covered_at=NULL, since_at=NULL, newest_at=NULL, next_url=NULL,"
                " joins_at=NULL, rereads=0, total=? WHERE listing=?",
                (page.total, page.listing),
            )
            return None
    if page.first:
        if next_url is None:  # else a walk whose page was given up begins again
            since = covered or page.start
        top = max(map(moment, page.times)) if page.times else utc(now)
        newest = top.isoformat()
    elif not joined(page, bound):
        if rereads < REREADS:
            db.execute("UPDATE walk SET rereads=rereads+1 WHERE listing=?", (page.listing,))
            return url
        log.warning(
            "page does not join the one above (nothing as new as %s) after %d more reads,"
            " going on: %s",
            bound,
            REREADS,
            url,
        )
    over = reached(page, moment(since))
    if not over and page.next_url is None:
        over = True
        if page.cut:
            log.warning(
                "listing ends before the walk's boundary %s, older entries are lost: %s",
                since,
                page.listing,
            )
    following = None if over else page.next_url
    if over and covered is not None:
        newest = max(covered, newest, key=moment)  # page 1 of an older listing
    bound = None if over else joins_at(page)
    db.execute(
        "INSERT INTO walk(listing,covered_at,since_at,newest_at,next_url,joins_at,total)"
        " VALUES(?,?,?,?,?,?,?)"
        " ON CONFLICT(listing) DO UPDATE SET covered_at=excluded.covered_at,"
        " since_at=excluded.since_at, newest_at=excluded.newest_at, next_url=excluded.next_url,"
        " joins_at=excluded.joins_at, rereads=0,"
        " total=coalesce(excluded.total, total)",
        (
            page.listing,
            newest if over else covered,
            None if over else since,
            None if over else newest,
            following,
            None if bound is None else bound.isoformat(),
            page.total,
        ),
    )
    return following
