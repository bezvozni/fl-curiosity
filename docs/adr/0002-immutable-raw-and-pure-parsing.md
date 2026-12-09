# ADR-0002: Pure parsing and transactional saving

- **Status:** Accepted; keeping every raw response was replaced by incident files (see the 2026-12-05 update of [ADR-0006](0006-layout-for-editing.md))
- **Date:** 2026-12-02

## Context

Marketplace layouts and JSON schemas change often. When fetching, parsing and writing are mixed,
a parser error loses the response and needs another fetch, and a half-written page corrupts the
database.

## Decision

1. Collection has separate stages: fetch a response → pure parse → save in one transaction.
2. Parsing functions open no network, browser or database, so a saved page re-parses offline.
3. Native fields, zero values, positions, ids, provenance and signs of incompleteness are kept;
   embedded JSON is decoded without running JavaScript.

## Consequences

- **Pros:** any real page can be re-parsed offline and become a regression sample; a failure
  before commit leaves nothing half saved.
- **Trade-offs:** parsers must be written as pure functions of the page.

## Verification

- `tests/fiverr/test_collect.py` — transactions are atomic, a failure rolls back, a repeat makes no duplicate.
- `tests/core/test_platforms.py` — real saved pages parse without the network.
- `tests/core/test_legacy_fields.py` — zeros, `None`, ids and native fields survive parsing.
- `tests/fiverr/test_database.py`, `tests/upwork/test_database.py` — a new version only when the content changed.
