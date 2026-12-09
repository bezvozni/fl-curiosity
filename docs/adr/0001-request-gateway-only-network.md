# ADR-0001: The request gateway is the only network layer

- **Status:** Accepted; the client's shape refined by [ADR-0010](0010-site-adapters.md)
- **Date:** 2026-12-02

## Context

The parsers used to reach a VPN hub directly, held their own session provider and talked to
CAPTCHA solvers. Session, proxy and protection logic was duplicated in every site and
infrastructure details leaked into site code. The network stack moved into a separate service,
the request gateway, which owns routing, proxy rotation and protection.

## Decision

1. Every collector reaches the network only through the request gateway.
2. Direct calls to the VPN hub (port 18889), direct network fallbacks and the retired
   `session_provider` are forbidden in runtime code.

## Consequences

- **Pros:** one place for network control; no solver logic in parsers; readiness is one health check.
- **Trade-offs:** collectors depend on a running gateway and cannot go around it.

## Verification

- `tests/guards.py` — the guards `direct_vpn_hub` and `session_provider_forbidden`.
- `tests/core/test_check_guards.py` — the guards themselves on synthetic violations.
- `tests/core/test_gateway.py` — the gateway client contract and its readiness check.
