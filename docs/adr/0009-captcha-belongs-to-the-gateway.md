# ADR-0009: CAPTCHA belongs to the gateway

- **Status:** Accepted; supersedes [ADR-0007](0007-retry-unknown-captcha-outcomes.md) and the CAPTCHA part of [ADR-0003](0003-explicit-failure-and-captcha-policy.md)
- **Date:** 2026-12-06

## Context

The collectors carried their own CAPTCHA code: a `--solve-challenges` flag, solver parameters,
parsing of solver outcomes, a solve counter and its cost in the morning report — while the
gateway already solved challenges itself and chose the solver.

## Decision

1. Collectors have no CAPTCHA flag, parameter, quota or counter.
2. A challenge the gateway could not pass never reaches a collector as a page: the gateway
   answers unavailable or failed ([ADR-0010](0010-site-adapters.md)). Parsers have no protection checks.
3. Solver keys, solver choice and spending live in the gateway.

## Consequences

- **Pros:** less code in three sites; changing solvers changes no collector.
- **Trade-offs:** CAPTCHA spending is visible only in the gateway.

## Verification

- `tests/core/test_gateway.py` — gateway outcomes and the shared pause.
- `tests/fiverr/test_collect.py` — an unsolved challenge is an ordinary error with a retry.
