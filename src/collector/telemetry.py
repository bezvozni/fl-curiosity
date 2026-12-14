"""OpenTelemetry of the collectors (shared skill ``telemetry``, issue #139).

The code marks its work with the OpenTelemetry API only. Whether anything is sent, and where,
is decided at launch: ``opentelemetry-instrument`` with the OTEL_* variables (README,
start-collectors.ps1) sets the SDK, the OTLP export to the stack and the threading, urllib and
logging instrumentations. Without it, or with OTEL_SDK_DISABLED=true, every call here does nothing
and the collector works the same; a stack that is down only loses the telemetry.

Service: one per process, ``parser-<platform>`` (OTEL_SERVICE_NAME).

Traces: one per page, span ``collect page`` (url.full, parser.platform, parser.task.kind,
parser.task.attempt, parser.outcome) with the steps ``take task``, ``fetch page`` (the
gateway's POST comes from the urllib instrumentation, with traceparent), ``parse page`` and
``save records``; a file is ``fetch file`` and ``save file``. Waits are spans of their own:
``wait gateway`` (the gateway said unavailable: every worker waits) and ``wait queue``
(nothing is ready yet).

parser.outcome: done (saved, something new), unchanged (saved, nothing new: no new version),
unavailable (404/410, the page is gone), postponed (the gateway was unavailable: nothing
reached the site, the page waits without spending an attempt; not an error), retry (failed
now, tried again later), failed (given up after the last attempt). retry and failed set
error.type and the span status ERROR.

Metrics: parser.tasks, parser.task.duration, parser.records.saved (new versions written),
parser.queue.size, parser.queue.ready (read every 15 s in a thread), parser.waits,
parser.wait.duration; cloud mode: parser.files.offloaded, parser.files.offloaded.bytes,
parser.offload.duration (one rclone run) and parser.files.outbox (files waiting for upload, as
last seen) (docs: MONITORING.md).

Logs (logger ``fl_curiosity``): only what a person reads: start, a gateway pause, a page
given up, an error around the queue, a crash and restart.
"""

from contextlib import contextmanager
import logging
import sys
import threading
import time
import weakref

from opentelemetry import metrics, trace
from opentelemetry.metrics import Observation
from opentelemetry.trace import Status, StatusCode

SCOPE = "fl_curiosity.collector"
tracer = trace.get_tracer(SCOPE)
meter = metrics.get_meter(SCOPE)
log = logging.getLogger("fl_curiosity")

DONE = "done"
UNCHANGED = "unchanged"
UNAVAILABLE = "unavailable"
POSTPONED = "postponed"
RETRY = "retry"
FAILED = "failed"

TASKS = meter.create_counter(
    "parser.tasks", unit="{task}", description="Pages and files worked, by kind and outcome"
)
# Seconds; the SDK's default boundaries (0, 5, 10 ... 10000) are for milliseconds and put every
# page faster than 5 s in one bucket. parser.wait.duration keeps them: waits last tens of seconds.
TASK_TIME_BUCKETS = [0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 16, 32, 64, 128]
TASK_TIME = meter.create_histogram(
    "parser.task.duration",
    unit="s",
    description="Time of one page or file, take to save",
    explicit_bucket_boundaries_advisory=TASK_TIME_BUCKETS,
)
RECORDS = meter.create_counter(
    "parser.records.saved", unit="{record}", description="New versions written to the database"
)
WAITS = meter.create_counter("parser.waits", unit="{wait}", description="Waits of a worker")
WAIT_TIME = meter.create_histogram(
    "parser.wait.duration", unit="s", description="Time a worker waited"
)

OFFLOADED = meter.create_counter(
    "parser.files.offloaded", unit="{file}", description="Files moved to cloud storage"
)
OFFLOADED_BYTES = meter.create_counter(
    "parser.files.offloaded.bytes", unit="By", description="Bytes moved to cloud storage"
)
OFFLOAD_TIME = meter.create_histogram(
    "parser.offload.duration", unit="s", description="Time of one rclone run of the offload"
)
OUTBOX: dict = {}  # {platform: files waiting for upload when last seen}
OUTBOX_LOCK = threading.Lock()


def outbox(platform, files):
    """Note how many files of platform wait in the outbox (gauge parser.files.outbox)."""
    with OUTBOX_LOCK:
        OUTBOX[platform] = files


def offloaded(platform, files, size, left, seconds, outcome):
    """One rclone run moved files (size bytes) of platform; left still wait. outcome: done, cut
    (its time limit stopped it) or failed."""
    labels = {"parser.platform": platform}
    OFFLOADED.add(files, labels)
    OFFLOADED_BYTES.add(size, labels)
    OFFLOAD_TIME.record(seconds, {**labels, "parser.offload.outcome": outcome})
    outbox(platform, left)


def outbox_sizes(options):
    with OUTBOX_LOCK:
        sizes = dict(OUTBOX)
    for platform, files in sizes.items():
        yield Observation(files, {"parser.platform": platform})


meter.create_observable_gauge(
    "parser.files.outbox",
    callbacks=[outbox_sizes],
    unit="{file}",
    description="Files waiting for upload to cloud storage, as last seen",
)

# Collectors of this process whose queue the gauges show: {collector: platform}. Their counts
# are read by a background thread every QUEUE_READ_SECONDS, not when the metrics are sent: two
# GROUP BY scans of a large queue took seconds and delayed every export (issue #159).
QUEUES: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
QUEUE_COUNTS: weakref.WeakKeyDictionary = (
    weakref.WeakKeyDictionary()
)  # {collector: (sizes, ready)} of the last reading
QUEUES_LOCK = threading.Lock()
QUEUE_READ_SECONDS = 15
queue_reader = None


def read_queues():
    """Count every watched queue now; a busy or missing database keeps its last reading."""
    with QUEUES_LOCK:
        collectors = list(QUEUES)
    for collector in collectors:
        try:
            counts = (collector.queue_sizes(), collector.queue_ready())
        except Exception:
            continue
        with QUEUES_LOCK:
            QUEUE_COUNTS[collector] = counts


def read_queues_forever():
    while True:
        read_queues()
        time.sleep(QUEUE_READ_SECONDS)


def queue_rows(ready):
    """Observations of the last reading: {(kind, status): rows} or {kind: rows ready now}."""
    with QUEUES_LOCK:
        readings = [
            (QUEUES[collector], counts[1] if ready else counts[0])
            for collector, counts in QUEUE_COUNTS.items()
            if collector in QUEUES
        ]
    for platform, counts in readings:
        for key, count in counts.items():
            labels = {"parser.platform": platform}
            if ready:
                labels["parser.task.kind"] = key
            else:
                labels["parser.task.kind"], labels["parser.queue.status"] = key
            yield Observation(count, labels)


def queue_sizes(options):
    """parser.queue.size: rows of each kind and queue status, as last read."""
    yield from queue_rows(False)


def queue_ready(options):
    """parser.queue.ready: rows of each kind a worker may take now (the backlog), as last read."""
    yield from queue_rows(True)


meter.create_observable_gauge(
    "parser.queue.size",
    callbacks=[queue_sizes],
    unit="{task}",
    description="Queue rows by kind and status",
)
meter.create_observable_gauge(
    "parser.queue.ready",
    callbacks=[queue_ready],
    unit="{task}",
    description="Queue rows a worker may take now, by kind: pages not yet worked or due again",
)


def watch_queue(collector, platform):
    """Show this collector's queue; the first call starts the reading thread."""
    global queue_reader
    with QUEUES_LOCK:
        QUEUES[collector] = platform
        if queue_reader is None:
            queue_reader = threading.Thread(
                target=read_queues_forever, name="read queues", daemon=True
            )
            queue_reader.start()


class StderrHandler(logging.StreamHandler):
    """The collector's own stderr handler, added once."""


def show_logs():
    """INFO of the collector reaches the stack and stderr (the autostart log files).

    opentelemetry-instrument puts its handler on the root logger; the level is set here so the
    collector's INFO lines pass, and stderr gets them too.
    """
    logger = logging.getLogger("fl_curiosity")
    logger.setLevel(logging.INFO)
    if not any(isinstance(handler, StderrHandler) for handler in logger.handlers):
        handler = StderrHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logger.addHandler(handler)


def error_type(error):
    """A short, fixed name of a failure for error.type.

    The site's HTTP status; else the gateway's own error code (a fixed vocabulary such as
    captcha_unsolved), so a dashboard does not show a bare HTTPFailure; else the class name.
    """
    status = getattr(error, "status_code", None)
    if type(status) is int and 100 <= status <= 599:
        return str(status)
    code = getattr(error, "code", None)
    if isinstance(code, str) and code:
        return code[:64]
    return type(error).__name__


class Work:
    """One page or file of the queue: its span, outcome and metrics."""

    def __init__(self, platform, task, span, started_ns):
        self.labels = {"parser.platform": platform, "parser.task.kind": task["kind"]}
        self.span = span
        self.started_ns = started_ns
        self.outcome = None
        self.error = None

    def saved(self, counts):
        """The page was saved; counts as storage.write gives them (seen, new, versions)."""
        versions = int(counts.get("versions") or 0)
        new = int(counts.get("new") or 0)
        self.span.set_attribute("parser.records", int(counts.get("seen") or 0))
        self.span.set_attribute("parser.records.new", new)
        self.span.set_attribute("parser.versions", versions)
        if "queued" in counts:
            self.span.set_attribute("parser.queued", int(counts["queued"] or 0))
        if versions:
            RECORDS.add(versions, self.labels)
        self.outcome = DONE if versions or new else UNCHANGED

    def file_saved(self, size):
        self.span.set_attribute("parser.file.bytes", size)
        self.outcome = DONE

    def gateway_busy(self, error):
        """Nothing reached the site: the page waits, no attempt spent, not an error."""
        self.span.set_attribute("parser.wait.reason", "gateway_unavailable")
        self.span.set_attribute("parser.wait.seconds", float(error.retry_after_seconds))
        self.span.set_attribute("parser.gateway.error", str(error.code)[:64])
        self.outcome = POSTPONED

    def failed(self, error, message, status, *, gone, final):
        if status:
            self.span.set_attribute("http.response.status_code", status)
        if gone:
            self.outcome = UNAVAILABLE
            return
        self.error = error
        self.outcome = FAILED if final else RETRY
        self.span.set_attribute("error.type", error)
        self.span.set_status(Status(StatusCode.ERROR, (message or error)[:300]))

    def end(self):
        outcome = self.outcome or FAILED
        self.span.set_attribute("parser.outcome", outcome)
        labels = {**self.labels, "parser.outcome": outcome}
        TASK_TIME.record((time.time_ns() - self.started_ns) / 1e9, labels)
        if self.error is not None:
            labels["error.type"] = self.error
        TASKS.add(1, labels)


@contextmanager
def work(platform, task, attempt, taken):
    """Span ``collect page`` from the moment the task was taken; ``taken`` = (start ns, end ns).

    The take is known only after it returned a task, so its span is written afterwards with
    its real times: a worker that finds nothing makes no trace.
    """
    name = "collect file" if task["kind"] == "media" else "collect page"
    attributes = {
        "parser.platform": platform,
        "parser.task.kind": task["kind"],
        "parser.task.attempt": attempt,
        "url.full": task["url"],
    }
    with tracer.start_as_current_span(name, attributes=attributes, start_time=taken[0]) as span:
        tracer.start_span("take task", start_time=taken[0]).end(end_time=taken[1])
        current = Work(platform, task, span, taken[0])
        try:
            yield current
        finally:
            current.end()


@contextmanager
def step(name, **attributes):
    """A step of the page: fetch page, parse page, save records, fetch file, save file.

    An exception marks the step ERROR, except a gateway that was unavailable (an exception
    with retry_after_seconds): that is a wait, so the step only notes the gateway's code.
    """
    with tracer.start_as_current_span(
        name, attributes=attributes, record_exception=False, set_status_on_exception=False
    ) as span:
        try:
            yield span
        except Exception as error:
            if hasattr(error, "retry_after_seconds"):
                span.set_attribute("parser.gateway.error", str(getattr(error, "code", ""))[:64])
            else:
                span.record_exception(error)
                span.set_status(Status(StatusCode.ERROR, f"{type(error).__name__}: {error}"[:300]))
            raise


@contextmanager
def waiting(platform, reason, seconds):
    """Span ``wait gateway`` / ``wait queue`` and the wait metrics around a worker's sleep."""
    name = "wait gateway" if reason == "gateway_unavailable" else "wait queue"
    labels = {"parser.platform": platform, "parser.wait.reason": reason}
    started = time.monotonic()
    with tracer.start_as_current_span(
        name, attributes={**labels, "parser.wait.seconds": float(seconds)}
    ):
        try:
            yield
        finally:
            WAITS.add(1, labels)
            WAIT_TIME.record(time.monotonic() - started, labels)
