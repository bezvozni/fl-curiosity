"""The queue of pages and files in a result database, and the one retry rule.

Every URL is queued once. A worker takes a ready page and moves its ready_at on by IN_WORK;
there is no running state, owner or claim. A done page waits for its refresh, a failed one a
retry pause; 'failed' (given up) and 'gone' (HTTP 404/410) are final.
"""

from .clock import utc
from .database import reading, transaction

# A taken page returns to the queue after this long if its worker never finished it.
IN_WORK = 600

# A page whose request never reached the site waits no longer than this: the worker that was
# refused pauses (gateway.pause), another one may take the page.
BUSY_PAGE = 60

# One retry rule for every page (ADR-0008): a failure waits 1 min, 5 min,
# 30 min, 2 h and 1 day; after the last pause the page is given up as 'failed'. A page the
# site says does not exist (HTTP 404/410) is 'gone' at once: removed on the site, not a fault.
#
# Pages misbehave all the time on the network: a redirect elsewhere, an
# unknown layout, an odd status. None of them stops collection or retries forever: after the
# last pause the page is given up as 'failed' with its last error, and its incident keeps both
# URLs, the status, the body and the time for a parser fix.
RETRY_PAUSES = (60, 300, 1800, 7200, 86400)

GONE_STATUSES = (404, 410)

QUEUE_ADD = """
INSERT INTO queue(url,kind,status,attempts,ready_at,added_at) VALUES(?,?,'pending',0,?,?)
ON CONFLICT(url) DO NOTHING
"""

QUEUE_NEW = """
SELECT url,kind,attempts FROM queue
WHERE kind=? AND status='pending' AND done_at IS NULL AND ready_at<=?
ORDER BY ready_at LIMIT 1
"""

QUEUE_NEXT = """
SELECT url,kind,attempts FROM queue
WHERE kind=? AND status IN ('pending','done') AND ready_at<=?
ORDER BY ready_at LIMIT 1
"""

QUEUE_TAKE = "UPDATE queue SET ready_at=? WHERE url=?"

QUEUE_WAKE = (
    "UPDATE queue SET ready_at=min(ready_at, ?), kind=?"
    " WHERE url=? AND status IN ('pending','done')"
)

QUEUE_REST = (
    "UPDATE queue SET ready_at=max(ready_at, ?2)"
    " WHERE url >= ?1 AND url < ?1 || char(1114111) AND status IN ('pending','done')"
)

QUEUE_DUE = (
    "UPDATE queue SET ready_at=min(ready_at, ?2)"
    " WHERE url >= ?1 AND url < ?1 || char(1114111) AND status IN ('pending','done')"
)

QUEUE_DONE = """
UPDATE queue SET status='done',attempts=0,error=NULL,ready_at=?,done_at=? WHERE url=?
"""

QUEUE_REVIVE = """
UPDATE queue SET status='pending',attempts=0,ready_at=? WHERE url=? AND status IN ('failed','gone')
"""

QUEUE_FAIL = "UPDATE queue SET status=?,attempts=?,error=?,ready_at=? WHERE url=?"


def given_up(attempts):
    """True when this failed attempt was the last one: every pause has been waited."""
    return attempts > len(RETRY_PAUSES)


def retry_pause(attempts):
    """Pause before the next try after this many attempts (at least one)."""
    return RETRY_PAUSES[min(max(attempts, 1), len(RETRY_PAUSES)) - 1]


def queue_add(db, url, kind, now):
    """Queue a page not queued yet; 1 when it was new."""
    return db.execute(QUEUE_ADD, (url, kind, now, utc(now).isoformat())).rowcount


def queue_wake(db, url, kind, now):
    """Queue a page, or make a queued one ready now, under this kind (a failed page
    stays failed)."""
    db.execute(QUEUE_ADD, (url, kind, now, utc(now).isoformat()))
    db.execute(QUEUE_WAKE, (now, kind, url))


def queue_revive(db, url, now):
    """Make a given-up page pending and ready now, its attempts counted from zero."""
    db.execute(QUEUE_REVIVE, (now, url))


def queue_rest(db, prefix, until):
    """Queued pages not wanted until then (a filter with no gigs, all its pages): every one
    whose URL starts with prefix waits; nothing else changes."""
    db.execute(QUEUE_REST, (prefix, until))


def queue_due(db, prefix, until):
    """Queued pages wanted again (a filter that has gigs again): every one whose URL starts
    with prefix is ready no later than then."""
    db.execute(QUEUE_DUE, (prefix, until))


def queue_take(database, now, kinds):
    """The next ready page of these kinds, in this order; its ready_at moves on by IN_WORK.

    Within a kind, a page never collected yet goes before refreshes and retries of collected
    ones (issue #141: a new job must not wait behind re-reads).
    """
    with transaction(database) as db:
        for kind in kinds:
            row = db.execute(QUEUE_NEW, (kind, now)).fetchone()
            if row is None:
                row = db.execute(QUEUE_NEXT, (kind, now)).fetchone()
            if row is not None:
                db.execute(QUEUE_TAKE, (now + IN_WORK, row[0]))
                return {"url": row[0], "kind": row[1], "attempts": row[2]}
    return None


def queue_done(db, url, refresh_at, observed_at):
    db.execute(QUEUE_DONE, (refresh_at, observed_at, url))


def queue_rename(db, url, kind):
    """Give a queued page the kind its URL has now (a kind took over some of another's URLs)."""
    db.execute("UPDATE queue SET kind=? WHERE url=?", (kind, url))


def queue_later(database, url, ready_at):
    """Put a page back without spending an attempt (nothing reached the site)."""
    with transaction(database) as db:
        db.execute(QUEUE_TAKE, (ready_at, url))


def queue_fail(database, task, error, status, now, instead=None, *, keep=False):
    """A page that did not work: pending after a pause, or given up (404/410, last attempt).

    instead(db) runs in the same transaction when the page is given up (not gone), so what
    replaces the page is queued together with its failure. keep: a page collection starts
    from (a seed) is never given up; after the last pause it is tried again at that pause
    (issue #148: a dead seed stops a platform's discovery). Returns the attempts made.
    """
    attempts = task["attempts"] + 1
    final = not keep and (status in GONE_STATUSES or given_up(attempts))
    with transaction(database) as db:
        db.execute(
            QUEUE_FAIL,
            (
                "pending" if not final else "gone" if status in GONE_STATUSES else "failed",
                attempts,
                (error or "error")[:500],
                now + retry_pause(attempts),
                task["url"],
            ),
        )
        if final and status not in GONE_STATUSES and instead is not None:
            instead(db)
    return attempts


def queue_next_ready(database, kinds):
    marks = ",".join("?" * len(kinds))
    with reading(database) as db:
        return db.execute(
            f"SELECT min(ready_at) FROM queue WHERE status IN ('pending','done') AND kind IN ({marks})",
            tuple(kinds),
        ).fetchone()[0]


def queue_counts(database):
    with reading(database) as db:
        return dict(db.execute("SELECT status,count(*) FROM queue GROUP BY status").fetchall())
