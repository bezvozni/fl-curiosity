# ADR-0003: Explicit failures

- **Status:** Accepted; the CAPTCHA policy superseded by [ADR-0009](0009-captcha-belongs-to-the-gateway.md), leases and routes by [ADR-0010](0010-site-adapters.md), unknown outcomes by [ADR-0007](0007-retry-unknown-captcha-outcomes.md) and [ADR-0008](0008-one-retry-rule.md)
- **Date:** 2026-12-02

## Context

When a site blocks, changes its schema or a response breaks off, silently going on turns a block
into a false empty result.

## Decision

1. An access error, an unknown schema (`ParseError`), an unavailable section or a missing endpoint
   is never a successful empty answer.
2. A busy gateway returns the page to the queue without spending an attempt.
3. A browser is not an automatic fallback for HTTP collection.

## Consequences

- **Pros:** data is not distorted by false zeros.
- **Trade-offs:** every failure needs a reason and a retry rule.

## Verification

- `tests/fiverr/test_collect.py` — an access error or unknown schema is not an empty success; a busy gateway spends no attempt.
- `tests/upwork/test_fetch.py` — a private job and a redirect off the site are explicit reasons, not empty pages.
