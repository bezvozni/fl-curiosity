# ADR-0023: A page of a part of a listing does not move its walk

- **Status:** Accepted; extends [ADR-0021](0021-a-walk-page-joins-the-one-above.md)
- **Date:** 2026-12-27

## Context

On 27.12 the first page of the newest jobs, asked for several times in five minutes, came from
listings of 72,380, 6,688 and 223 jobs. A page of a small one begins with a fresh job and goes on
with a few jobs of several days. The walk took it for its boundary: 5 of about 60 jobs of the last
hour were seen and the boundary moved past the rest. The check of ADR-0021 does not see page 1.

## Decision

1. `walk.total` keeps the site's own count of the listing. A page naming less than half of it (of
   200 entries or more), or no entries at all, neither moves nor ends the walk.
2. Such a page, and one that does not join (ADR-0021), is read again after 2 minutes, up to 20
   times. Then the listing itself is so: the walk goes on and logs a warning.
3. A page naming more than twice the stored total shows that the walks so far saw only a part: the
   boundary is dropped and the listing is walked from its start.
4. Boundaries stored before this rule are dropped once, when the column is added.

## Consequences

- **Pros:** a partial answer costs a request, not jobs. The jobs it does show are still saved.
- **Trade-offs:** a listing that really halves waits 40 minutes once. A part larger than half of
  the listing is not noticed.

## Verification

- `tests/core/test_walk.py` - a part on page 1 and inside a walk, a part seen first, a real drop.
- `tests/upwork/test_database.py` - a partial first page on the collector.
