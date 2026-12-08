# ADR-0007: Unknown outcomes are retried like any error

- **Status:** Superseded by [ADR-0008](0008-one-retry-rule.md) (pauses) and [ADR-0009](0009-captcha-belongs-to-the-gateway.md) (CAPTCHA)
- **Date:** 2026-12-06

## Context

ADR-0003 blocked an automatic retry when it was unknown whether a paid CAPTCHA or a gateway lease
had been spent, which left pages in quarantine for an operator. The sums involved are negligible.

## Decision

An unknown CAPTCHA or lease outcome is an ordinary error with a retry; there are no quarantines
or pinned tasks.

## Consequences

- **Pros:** no page waits for a person.
- **Trade-offs:** a rare extra paid solve.

## Verification

- `tests/fiverr/test_collect.py` — a failed page returns to the queue with a retry pause.
