# ADR-0013: Freelancehunt on the shared collector and relational database

- **Status:** Accepted; completes [ADR-0011](0011-one-results-layout.md) and [ADR-0012](0012-relational-results.md)
- **Date:** 2026-12-07

## Context

Fiverr and Upwork already ran on the shared collector and relational database. Freelancehunt kept
its browser-era machinery: multi-request page snapshots, its own store, supervisor and deploy
tooling, and a database with JSON fields.

## Decision

1. Freelancehunt is a site like the others: `collect.py`, an adapter `fetch.py`, page kinds in
   `kinds/`, `db/schema.sql`, `freelancehunt.sqlite`, files in `downloads/freelancehunt/`.
2. One request, one page: `feed` (the public `v2/projects` API), `project`, `employer`,
   `freelancer`, `reviews` (a JSON endpoint with an XHR header), `work`.
3. Relative times of the site ("3 hours ago") are not stored: they change on every read and would
   make versions without new facts.
4. Not carried over: downloading YouTube videos of portfolios; their links stay in `work_media`.

## Consequences

- **Pros:** one collector, one database layout and one sample format for all sites; about
  7,000 lines of old machinery removed.
- **Trade-offs:** a profile is saved without reviews until its reviews page is read; bids hidden
  from guests are counted (`bids_count`) but not shown (`bids_shown`).

## Verification

- `tests/freelancehunt/test_collect.py` — the Freelancehunt collector over a fake adapter.
- `tests/core/test_entity_contract.py` — its kinds follow the contract on real samples.
- `tests/core/test_entity_map.py` — its entity map matches the code.
