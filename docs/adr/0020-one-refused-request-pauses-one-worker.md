# ADR-0020: One refused request pauses one worker

- **Status:** Accepted; supersedes "the whole process pauses" of [ADR-0010](0010-site-adapters.md)
- **Date:** 2026-12-27

## Context

Any unavailable answer paused every worker for up to 5 minutes. Most of these answers are about
one request: a solver refused the CAPTCHA of a new session, one IP rests. On 27.12 the gateway
opened 11 Upwork sessions in 20 minutes; all were closed unused, because it closes a session after
15 s without a request while every worker was waiting. 422 jobs stood in the queue.

## Decision

1. An unavailable answer pauses the worker thread that got it: the gateway's `retry_after`, or
   30 s, 60 s, 120 s ... at most 5 min, short again after that worker's next page.
2. The whole process pauses when the gateway does not answer, or answers `shutting_down`,
   `gateway_unavailable` or `rate_limited`.

## Consequences

- **Pros:** open sessions, each paid for with a CAPTCHA, go on being used while others fail.
- **Trade-offs:** one log line per waiting worker. When every request is refused, each worker asks
  at most once in 5 minutes, as before.

## Verification

- `tests/core/test_gateway.py` - one worker's pause, the shared one, their growth and reset.
