# ADR-0011: One result layout and one collector for every site

- **Status:** Accepted; the JSON storage of items 2–3 replaced by [ADR-0012](0012-relational-results.md)
- **Date:** 2026-12-07

## Context

Page data was stored two or three times (current state, snapshots, queue observations; one queue
database had grown to 36 GB); listing positions were written on every fetch; three sites had
three queues and every change was made three times.

## Decision

1. One database per site with one shared layout and module ([`storage/`](../../src/fl_curiosity/storage/__init__.py)).
   A database of another layout is refused; there are no migrations.
2. A new version is written only when the content changed; otherwise `last_seen_at` moves.
3. No coordination keeps two workers off one page: a rare duplicate fetch is harmless.
4. The queue has no owners or running state: a worker takes a ready page and moves its
   `ready_at` on by `IN_WORK` (10 min); an unfinished page comes back by itself.
5. One collector for every site ([`collection/`](../../src/fl_curiosity/collection/__init__.py)):
   queue, page and file workers, incident files, the `status.json` heartbeat and self-recovery
   (a page error is an incident and a retry; an error around the queue an incident and a pause; a
   crash of the run an incident and a restart). A site only describes its `Site`: seeds, order,
   refresh times, what leads where, media.
6. Downloaded files lie beside the databases in `downloads/<site>/`.

## Consequences

- **Pros:** data is stored once; the same layout everywhere; a fix is made once.
- **Trade-offs:** listing positions of Upwork jobs are not kept.

## Verification

- `tests/fiverr/test_database.py`, `tests/upwork/test_database.py` — versions only on change.
- `tests/fiverr/test_collect.py` — the collector, queue and self-recovery.
- `tests/core/test_entity_map.py` — the entity maps match the code.
