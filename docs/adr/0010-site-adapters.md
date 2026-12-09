# ADR-0010: Three layers — gateway, site adapter, parser

- **Status:** Accepted; refines [ADR-0001](0001-request-gateway-only-network.md), supersedes the lease and transport parts of [ADR-0003](0003-explicit-failure-and-captcha-policy.md)
- **Date:** 2026-12-06

## Context

After ADR-0001 the collectors still held much network code: a transport with gateway sessions,
cookies, leases and challenge parsing; per-site pacing and IP cool-down; route selection and
network options in the command line; browser wrappers. Every site solved the same network
questions its own way.

## Decision

1. **Gateway** — network, routes, sessions, cookies, protection, CAPTCHA, pauses and cool-down.
   Only [`collector/gateway.py`](../../src/collector/gateway.py) calls it (`fetch(url) -> Response`).
   Its outcomes are `page`, `unavailable` (`GatewayBusy`: wait the gateway's `retry_after`, no
   attempt spent, the whole process pauses) and `failed` (400 `GatewayRejected`, 502 a retried
   page error). See [docs/gateway-contract.md](../gateway-contract.md).
2. **Site adapter** — `<site>/fetch.py`: hosts, APIs, request headers (`Range`, `Accept`, XHR),
   chunked file downloads and the meaning of special answers (a private Upwork job). It exposes
   `get(url) -> Response` and, where needed, `media(url)`.
3. **Parsers, collectors, queues and databases** know no network: they get the adapter's `get`
   (a fake one in tests). The guard `network_outside_gateway` forbids network libraries outside
   `gateway.py` and `gateway.fetch` outside adapters.

## Consequences

- **Pros:** one place for the network and one for each site's specifics; a new site is an adapter
  and parsers.
- **Trade-offs:** a feature the gateway lacks has to wait for it.

## Verification

- `tests/guards.py` — the guard `network_outside_gateway`.
- `tests/core/test_check_guards.py` — the guard on synthetic violations.
- `tests/core/test_gateway.py` — `fetch`, the three outcomes, `replaced`, the shared pause.
- `tests/upwork/test_fetch.py` — the Upwork adapter: private job, redirect off the site.
- `tests/freelancehunt/test_collect.py`, `tests/fiverr/test_collect.py` — collectors over fake adapters.
