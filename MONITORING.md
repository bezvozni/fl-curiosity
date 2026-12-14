# Collector telemetry: OpenTelemetry

The Fiverr, Upwork and Freelancehunt collectors send traces, metrics and logs with OpenTelemetry
([ADR-0014](docs/adr/0014-opentelemetry.md)). The code uses only the OpenTelemetry API
([`collector/telemetry.py`](src/collector/telemetry.py)); the SDK, the OTLP export and the
instrumentations (`threading`, `urllib`, `logging`) come from the `opentelemetry-instrument` wrapper.
Without the wrapper, or with `OTEL_SDK_DISABLED=true`, every telemetry call does nothing and the
collector works the same. If the backend is down only telemetry is lost: export runs in the SDK's
background threads.

## Launch

```bash
pip install -e ".[telemetry]"
export OTEL_SERVICE_NAME=parser-fiverr          # parser-upwork, parser-freelancehunt
export OTEL_RESOURCE_ATTRIBUTES="deployment.environment.name=prod,service.version=<commit>"
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
export OTEL_BSP_SCHEDULE_DELAY=200              # traces every 0.2 s
export OTEL_BLRP_SCHEDULE_DELAY=200             # logs every 0.2 s
export OTEL_METRIC_EXPORT_INTERVAL=1000         # metrics every second
export OTEL_SEMCONV_STABILITY_OPT_IN=http,database
export OTEL_EXPORTER_OTLP_TIMEOUT=2             # a stopped backend delays exit by seconds, not ~20 s
opentelemetry-instrument fl-curiosity collect fiverr --workers 8 --media-workers 2
```

Logs are sent by `opentelemetry-instrumentation-logging`; do not set the old
`OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED`, which disables it (version 0.67b1). A test
version sets `deployment.environment.name=test`.

## Signals

| Where (file:function) | What happens | Signal | Name | Attributes |
|---|---|---|---|---|
| `collector/workers.py:Collector.one` | one queued page from taking to saving | span (trace root) | `collect page` (`collect file` for media) | `parser.platform`, `parser.task.kind`, `parser.task.attempt`, `url.full`; result: `parser.outcome`, `parser.records`, `parser.records.new`, `parser.versions`, `parser.queued`, `parser.file.bytes`, `http.response.status_code`, `error.type`; while the gateway is unavailable `parser.wait.reason`, `parser.wait.seconds`, `parser.gateway.error` |
| `collector/workers.py:Collector.step` | take a page from the queue | span | `take task` | the time it took (written once a task is found; an empty poll makes no trace) |
| `collector/workers.py:Collector.attempt` | fetch the page through the adapter and gateway | span | `fetch page` / `fetch file` | `http.response.status_code`; a failure is an exception event and ERROR; an unavailable gateway is not an ERROR, only `parser.gateway.error` |
| `gateway.py:call` | POST to the gateway's `/v1/fetch` | automatic (urllib) | `POST` | set by the instrumentation, with a `traceparent` header |
| `collector/pages.py:save` | parse the page with its kind | span | `parse page` | a parse error: exception and ERROR |
| `collector/pages.py:save` | write to the database in one transaction | span | `save records` / `save file` | |
| `collector/workers.py:Collector.step` | the gateway is unavailable, every worker waits | span | `wait gateway` | `parser.platform`, `parser.wait.reason=gateway_unavailable`, `parser.wait.seconds` |
| `collector/workers.py:Collector.idle` | no ready pages | span | `wait queue` | `parser.platform`, `parser.wait.reason=queue_empty`, `parser.wait.seconds` |
| `telemetry.py:Work.end` | a page is finished | counter | `parser.tasks` | `parser.platform`, `parser.task.kind`, `parser.outcome`, `error.type` |
| same | its time from taking to the end | histogram | `parser.task.duration` (s; buckets 0.05 … 128) | `parser.platform`, `parser.task.kind`, `parser.outcome` |
| `telemetry.py:Work.saved` | new versions in the database | counter | `parser.records.saved` | `parser.platform`, `parser.task.kind` |
| `telemetry.py:queue_sizes` | the queue, read by a background thread every 15 s (read-only, not at export time) | observable gauge | `parser.queue.size` | `parser.platform`, `parser.task.kind`, `parser.queue.status` (`pending` not collected yet, `done` collected and waiting for its refresh, `failed`, `gone`) |
| `telemetry.py:queue_ready` | pages a worker may take right now | observable gauge | `parser.queue.ready` | `parser.platform`, `parser.task.kind` |
| `telemetry.py:waiting` | worker waits | counter and histogram | `parser.waits`, `parser.wait.duration` (s) | `parser.platform`, `parser.wait.reason` |
| `telemetry.py:offloaded` | cloud mode: one rclone run of the offload (issue #22) | counters and histogram | `parser.files.offloaded`, `parser.files.offloaded.bytes`, `parser.offload.duration` (s) | `parser.platform`; the histogram also `parser.offload.outcome` (`done`, `cut` by its time limit, `failed`) |
| `telemetry.py:outbox` | cloud mode: files placed and waiting for upload, at the start and end of each run; absent until the first run (unknown, not zero) | observable gauge | `parser.files.outbox` | `parser.platform` |
| `collector/workers.py:Collector.run` | the collector started | log INFO | | site, workers, database |
| `gateway.py:pause` | the gateway is unavailable, a shared pause starts (one line per pause) | log WARNING | | gateway code, seconds |
| `collector/workers.py:Collector.failed` | a page is given up after its last attempt | log WARNING | | site, kind, URL, error |
| `collector/workers.py:Collector.work` | an error around the queue (a locked database …) | log ERROR | | site, error |
| `collector/workers.py:run_forever` | the run crashed and restarts, or every worker returned | log ERROR / WARNING | | site, pause |

The tracer and meter are `fl_curiosity.collector`; the logger is `fl_curiosity`.

## Page outcome (`parser.outcome`)

| Value | When | Span status |
|---|---|---|
| `done` | saved with something new: a new entity or a new version | OK |
| `unchanged` | saved, nothing new: the content matched the last version | OK |
| `unavailable` | 404/410: the page is gone (`gone` in the queue) | OK |
| `postponed` | the gateway is unavailable (`GatewayBusy`): nothing reached the site, no attempt spent | OK |
| `retry` | a failure; the page is retried after a pause. `error.type` is the site's HTTP status, else the gateway's code when it gave up on the page (`captcha_unsolved` …), else the error class (`ParseError`, `ValueError`) | ERROR |
| `failed` | a failure on the last attempt; the page is given up (`failed` in the queue) with a WARNING log | ERROR |

Failure details (body, headers, traceback) are written to the collector's `incidents/` folder, never
to telemetry.

## Not sent

Response bodies and HTML, headers, cookies, secrets, accumulated state and error lists. Page URLs
are the sites' public addresses. Metric attributes are only site, kind, outcome, wait reason, queue
status and a short error code.

## Heartbeat

`status.json` in the collector folder is not telemetry: the morning report reads its age.

## Verification

`tests/core/test_telemetry.py` exports to memory and checks span names and nesting, outcomes,
ERROR status and metrics.
