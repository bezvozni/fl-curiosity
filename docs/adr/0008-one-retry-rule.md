# ADR-0008: One retry rule for every page

- **Status:** Accepted; supersedes the per-error pauses of [ADR-0007](0007-retry-unknown-captcha-outcomes.md)
- **Date:** 2026-12-06

## Context

Every site had its own retries: per-reason pauses, allow-lists of retryable errors, a `blocked`
state that stopped other tasks, network retry tables. The same error behaved differently in
different places.

## Decision

1. Any page error writes an incident file and returns the page to the queue as `pending`, after a
   pause by its attempts: 1 min, 5 min, 30 min, 2 h, 1 day (`storage.RETRY_PAUSES`).
2. After the last pause the page is given up as `failed` with its last error. Only the site saying
   the page does not exist (HTTP 404/410) is final at once, as `gone`.
3. There is no `blocked` state; one page's error never stops another.
4. Error classes are labels for reports and telemetry; they do not change the pause.
5. Seeds (the pages collection starts from) are never given up: after the last pause they are
   retried daily, and a start makes them ready again.

The incident keeps both URLs (requested and after redirects), the status, the body and the time.

## Consequences

- **Pros:** one place for the rule; nothing stays stuck.
- **Trade-offs:** a page that keeps failing is given up after about a day and a half and waits
  for a parser fix.

## Verification

- `tests/fiverr/test_collect.py` — pauses, given up after the last one, 404/410 final, seeds kept.
