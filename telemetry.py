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
unavailable (404/410, the page is gone), retry (failed now, tried again later; or the gateway
was unavailable and the page waits without spending an attempt), failed (given up after the
last attempt). retry and failed set error.type and the span status ERROR, except a gateway
that was unavailable: nothing reached the site, so that is a wait, not an error.

Metrics: parser.tasks, parser.task.duration, parser.records.saved (new versions written),
parser.queue.size, parser.waits, parser.wait.duration (docs: MONITORING.md).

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
RETRY = "retry"
FAILED = "failed"

TASKS = meter.create_counter(
    "parser.tasks", unit="{task}", description="Pages and files worked, by kind and outcome"
)
TASK_TIME = meter.create_histogram(
    "parser.task.duration", unit="s", description="Time of one page or file, take to save"
)
RECORDS = meter.create_counter(
    "parser.records.saved", unit="{record}", description="New versions written to the database"
)
WAITS = meter.create_counter("parser.waits", unit="{wait}", description="Waits of a worker")
WAIT_TIME = meter.create_histogram(
    "parser.wait.duration", unit="s", description="Time a worker waited"
)

# Collectors of this process whose queue the gauge reads: {collector: platform}.
QUEUES = weakref.WeakKeyDictionary()
QUEUES_LOCK = threading.Lock()


def queue_sizes(options):
    """parser.queue.size: rows of each queue status, read when the metrics are sent."""
    with QUEUES_LOCK:
        collectors = list(QUEUES.items())
    for collector, platform in collectors:
        try:
            counts = collector.queue_sizes()
        except Exception:
            continue  # a busy or missing database skips one reading
        for status, count in counts.items():
            yield Observation(count, {"parser.platform": platform, "parser.queue.status": status})


meter.create_observable_gauge(
    "parser.queue.size",
    callbacks=[queue_sizes],
    unit="{task}",
    description="Queue rows by status",
)


def watch_queue(collector, platform):
    with QUEUES_LOCK:
        QUEUES[collector] = platform


def show_logs():
    """INFO of the collector reaches the stack and stderr (the autostart log files).

    opentelemetry-instrument puts its handler on the root logger; the level is set here so the
    collector's INFO lines pass, and stderr gets them too.
    """
    logger = logging.getLogger("fl_curiosity")
    logger.setLevel(logging.INFO)
    if not any(getattr(handler, "fl_curiosity", False) for handler in logger.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        handler.fl_curiosity = True
        logger.addHandler(handler)


def error_type(error):
    """A short, fixed name of a failure for error.type: the HTTP status or the class name."""
    status = getattr(error, "status_code", None)
    if type(status) is int and 100 <= status <= 599:
        return str(status)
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
        """The page was saved; counts as results.write gives them (seen, new, versions)."""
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
        self.span.set_attribute("parser.wait.reason", "gateway_unavailable")
        self.span.set_attribute("parser.wait.seconds", float(error.retry_after_seconds))
        self.error = "GatewayBusy"
        self.outcome = RETRY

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


def step(name, **attributes):
    """A step of the page: fetch page, parse page, save records, fetch file, save file."""
    return tracer.start_as_current_span(name, attributes=attributes)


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
