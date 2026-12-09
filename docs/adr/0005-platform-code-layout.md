# ADR-0005: One code layout for every site

- **Status:** Superseded by [ADR-0006](0006-layout-for-editing.md)
- **Date:** 2026-12-03

## Context

Each site had grown its own layout of commands, fetching, parsing and storage code.

## Decision

Each site got the same layout: `urls.py` with every URL rule, `parsing/` with pure functions,
`db/` with the schema and SQL, a site adapter for fetching, commands in `runs/`; imports only go
downwards. It was replaced a few days later by one module per page kind (ADR-0006).

## Consequences

- **Pros:** sites became comparable.
- **Trade-offs:** one entity was spread over many folders, which ADR-0006 fixed.

## Verification

- `tests/fiverr/test_layout.py` — URL patterns only in the URL module; layers import downwards.
- `tests/core/test_entity_contract.py` — every page kind follows the shared contract.
