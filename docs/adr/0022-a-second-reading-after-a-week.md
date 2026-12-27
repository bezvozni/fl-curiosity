# ADR-0022: An Upwork job page is read a second time, a week after publication

- **Status:** Accepted
- **Date:** 2026-12-27

## Context

A job page was read once, in the first hours of the job: re-reading by age had taken most of the
requests. So the database did not say how a job ended: how many proposals came, whether somebody
was hired, whether it was closed. The owner chose one more reading after a week (issue #48).

## Decision

1. An open job is read again 7 days after it was published, and never after that. A job first read
   later than that, a private or a closed one is not read again.
2. At start, jobs published since `COLLECT_FROM` and queued for never get their second reading.
3. New job pages go before second readings (`queue_take`).
4. The view `job_outcome` shows the first and the last reading of a job.

## Consequences

- **Pros:** demand and hiring become visible for the price of one page per job.
- **Trade-offs:** twice the job pages, so about twice the traffic and CAPTCHAs of Upwork. A job
  closed within the week shows only that it is closed, not whom it hired. `job_current` of such a
  job is the closed page; its terms are in the earlier version.

## Verification

- `tests/upwork/test_database.py` - the pause of a job page, jobs collected before the rule, the view.
