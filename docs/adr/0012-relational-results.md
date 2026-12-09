# ADR-0012: Typed tables for every entity instead of JSON

- **Status:** Accepted; replaces items 2–3 of [ADR-0011](0011-one-results-layout.md)
- **Date:** 2026-12-07

## Context

After ADR-0011 an entity's fields were one JSON value. The databases are read by people and by
SQL agents looking for work; they need an ordinary relational schema where every field is a
named, typed column.

## Decision

1. Each site has its own `<site>/db/schema.sql` with a comment on every column; SQLite keeps the
   comments in `sqlite_master.sql`, so an agent sees them.
2. An entity is two tables: `X` (the site's id as primary key, `first_seen_at`, `last_seen_at`,
   `current_version_id`) and `X_version` (one row per version, every field a column,
   `observed_at`, `last_seen_at`, `content_hash`).
3. Lists of a version are tables keyed by `version_id`; lookups are upserted by their key. A table
   `X` without `X_version` keeps one row per id, written once.
4. Foreign keys are declared and enforced; a referenced entity gets its id row first.
5. The view `X_current` has one row per id with its current version; indexes serve "what changed
   in the last hour" and one record's history.
6. Money is integer cents with a currency code; times are ISO 8601 UTC; flags `1`/`0`; `NULL`
   means the page did not say, `0` is a real zero.
7. There is no JSON. A site field without a column is named in `unmapped_field` (name, type,
   example) so the parser can learn it.
8. A kind module writes no SQL: `records(data)` returns `Ref` and `Seen` items.

## Consequences

- **Pros:** every field visible and typed; plain SQL; keys guarantee consistency.
- **Trade-offs:** a new site field needs a column and a `records` line; a new layout starts from
  an empty database.

## Verification

- `tests/fiverr/test_database.py`, `tests/upwork/test_database.py` — tables, versions, keys.
- `tests/upwork/test_discrepancies.py` — card and job page facts compared column by column.
- `tests/core/test_version_indexes.py` — the version indexes exist.
- `tests/core/test_entity_map.py` — the entity maps match the schema.
