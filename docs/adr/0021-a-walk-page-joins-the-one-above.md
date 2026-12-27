# ADR-0021: A page of a walk must join the page above it

- **Status:** Accepted; extends [ADR-0019](0019-walk-to-a-time-not-a-known-entry.md)
- **Date:** 2026-12-27

## Context

On 27.12 Upwork answered page 4 of the newest jobs search with jobs of 25.12 17:30 - 26.12 01:19,
though page 3 ended at 27.12 12:45. Fifteen minutes later the same page showed the right jobs, on
several routes. The walk took the old page for its boundary, and 11 hours of jobs were never read.

## Decision

1. A walk keeps the time where its last page ended (`walk.joins_at`), less ten usual gaps between
   the page's entries (at least 10 minutes). A few entries far older than the rest are not the end.
2. A page with no entry as new as that does not join: it neither moves nor ends the walk and is
   read again after 10 minutes, up to 3 times. After that the hole is the listing's own: the walk
   goes on and logs a warning.
3. `covered_at` never moves back.
4. Boundaries stored before this rule are dropped once, when the columns are added: every search is
   walked again down to `COLLECT_FROM`.

## Consequences

- **Pros:** one wrong answer of the site no longer loses what lies below.
- **Trade-offs:** a real hole in a listing delays its walk by half an hour. A page only slightly
  older than the right one (less than ten gaps) is not noticed. Known jobs are not read again, but
  the search pages since 27.12 are, once.

## Verification

- `tests/core/test_walk.py` - an old page in a walk, an old page 1, a real hole, dropped boundaries.
- `tests/upwork/test_database.py` - an old search page on the collector.
