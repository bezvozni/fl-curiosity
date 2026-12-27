# ADR-0019: A newest-first listing is walked to a stored time, not to a known entry

- **Status:** Accepted
- **Date:** 2026-12-27

## Context

The collecting computer is often off for hours or days, and the owner wants every job published
meanwhile. The Upwork collector read the next search page only while the last card of a page was
new. That is right only if everything below a known card is known. It is not when the computer
stops in the middle of catching up: the next run meets the jobs already saved, stops there, and
the older part is never read. Searches also stopped each other: a category met jobs the general
search had just saved. A search page once given up ended every later walk that came to it.

## Decision

1. The boundary of a walk is a publication time kept in the table `walk` (`covered_at`) per
   search. It moves on, to the newest entry seen when the walk began, only when the walk is over.
2. One walk of a listing runs at a time. Its next page is kept in the same transaction as the page
   just saved, so a stopped walk goes on after a start. Listings only grow at the top, so the same
   page number then holds newer entries and nothing between is skipped.
3. A walk is over when a quarter of a page's entries are at or below the boundary (a few old
   entries among fresh ones do not end it), or at the end of what the site shows. If the site cuts
   the listing before the boundary and no finer search covers it, the loss is logged.
4. A walk whose page was given up begins again from the first page with the same boundary. A page
   the site still names (the next page, a finer search, the next Freelancehunt feed page) is
   started again when it was given up or gone.
5. The first walk of a search ends at `COLLECT_FROM` (`upwork/collect.py`), 27.12.2026: the owner
   decided to collect from that day and not to catch up the outage of 15.12-27.12.

## Consequences

- **Pros:** an outage of any length, or several in a row, leaves no gap in what the site still
  lists; how far each search is caught up can be read from the database.
- **Trade-offs:** pages with known jobs are read again after a stop. Jobs opened and closed while
  the computer was off are not listed by the sites and stay unknown. The new table is added to
  existing databases on opening; the layout number stays.

## Verification

- `tests/core/test_walk.py` — the boundary, a stop in the middle, a page given up, old entries.
- `tests/upwork/test_database.py` — an outage and a second one while catching up, on the collector.
- `tests/freelancehunt/test_collect.py` — a lost feed page is read again.
