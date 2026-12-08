# ADR-0006: One module per page kind, a registry and real samples

- **Status:** Accepted
- **Date:** 2026-12-05

## Context

Under ADR-0005 one entity was spread over URL rules, parsing, saving and planning modules, so
adding a field or fixing a changed page touched several folders.

## Decision

1. **One page kind, one module** `<site>/kinds/<kind>.py`: its URL test, pure parsing, `records`
   (what the page saw, without SQL), the pages it leads to, when it is complete, ending with
   `KIND = Kind(...)` ([`collection/kind.py`](../../src/fl_curiosity/collection/kind.py)).
2. **A registry** `kinds/__init__.py` lists `ENTITIES` in URL-matching order; the collector learns
   page kinds only from there.
3. **Shared code** sits beside the kinds: `urls.py`, `fields.py`, `db/schema.sql`.
4. **Samples**: real pages in `tests/fixtures/<site>/samples/` with their expected parse; every
   test run checks them, and an incident file becomes a sample with `samples --from-incident`.
5. **Boundaries** checked by tests: a kind module opens no network; URL patterns only in
   `urls.py`; every module in `kinds/` is registered under its own name.

### Update 2026-12-05: raw pages are not kept

A trial showed 300 Upwork requests filling 346 MB. Raw pages are no longer stored: what is needed
is extracted at collection, and a missing field is fixed in the parser. A page that fails to
parse or save keeps its body beside its incident file, which is also the way to a new sample.

## Consequences

- **Pros:** a change to one page kind touches one module; a new kind is a module, a registry
  line, a table and a URL rule; site changes are checked on real pages before deployment.
- **Trade-offs:** kind modules are long; the schema is shared and lives apart from them.

## Verification

- `tests/fiverr/test_layout.py` — every kind module is registered under its name; URL patterns only in the URL module.
- `tests/core/test_entity_contract.py` — every registered kind follows the contract and parses its samples.
- `tests/core/test_entity_map.py` — the entity maps match the code.
