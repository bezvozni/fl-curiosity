# ADR-0014: Collector telemetry on OpenTelemetry

- **Status:** Accepted
- **Date:** 2026-12-07

## Context

The collectors sent events through a home-made tracker: a snapshot of the whole state on every
counter change, details only for one site, context that never reached worker threads.

## Decision

1. Only the OpenTelemetry API is used in code (`telemetry.py`); the SDK, OTLP export and
   instrumentation (`threading`, `urllib`, `logging`) come from `opentelemetry-instrument` at
   launch. One service per site: `parser-fiverr`, `parser-upwork`, `parser-freelancehunt`.
2. One trace per page: `collect page` with `take task`, `fetch page` (the gateway POST carries
   `traceparent`), `parse page`, `save records`; the result is `parser.outcome`. Waits are spans
   `wait gateway` and `wait queue`.
3. Metrics: `parser.tasks`, `parser.task.duration`, `parser.records.saved`, `parser.queue.size`,
   `parser.queue.ready`, `parser.waits`, `parser.wait.duration`.
4. Logs are standard `logging` (logger `fl_curiosity`), only rare events for a person.
5. The `sqlite3` instrumentation is off: a span per statement buries the tree.

Details: [MONITORING.md](../../MONITORING.md).

## Consequences

- **Pros:** the three sites look alike; work in threads is visible; without a backend the
  collector works the same.
- **Trade-offs:** telemetry needs the extra packages and the launch wrapper.

## Verification

- `tests/core/test_telemetry.py` — spans, outcomes, ERROR status and metrics exported to memory.
- `tests/fiverr/test_collect.py` — the collector runs with telemetry calls in place.
