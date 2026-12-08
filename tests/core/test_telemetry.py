"""OpenTelemetry of the collector (issue #139): spans, outcomes and metrics, exported to memory."""

import time
import unittest

from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from fl_curiosity import collector as shared
from fl_curiosity import telemetry
from fl_curiosity.fiverr import collect
from fl_curiosity.gateway import GatewayBusy, HTTPFailure, refusal
from fl_curiosity.tests.fiverr.test_collect import GIG, PAGES, Database, Site

# One provider per process (the API allows it to be set once); collector.py and
# telemetry.py take their tracer and meter through the API, so they use these.
SPANS = InMemorySpanExporter()
METRICS = InMemoryMetricReader()
if not isinstance(trace.get_tracer_provider(), TracerProvider):
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(SPANS))
    trace.set_tracer_provider(provider)
    metrics.set_meter_provider(MeterProvider(metric_readers=[METRICS]))


def points(name):
    """{frozenset(attributes): value} of one metric as the reader holds it now."""
    found = {}
    data = METRICS.get_metrics_data()
    for resource in data.resource_metrics if data else ():
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                if metric.name != name:
                    continue
                for point in metric.data.data_points:
                    value = getattr(point, "value", None)
                    if value is None:
                        value = point.count
                    found[frozenset(point.attributes.items())] = value
    return found


def delta(before, after, **attributes):
    key = frozenset(attributes.items())
    return after.get(key, 0) - before.get(key, 0)


class TelemetryTest(Database):
    def setUp(self):
        super().setUp()
        SPANS.clear()

    def pages(self, url=GIG):
        spans = SPANS.get_finished_spans()
        return [s for s in spans if s.name == "collect page" and s.attributes["url.full"] == url]

    def children(self, parent):
        return [
            s.name
            for s in SPANS.get_finished_spans()
            if s.parent is not None and s.parent.span_id == parent.context.span_id
        ]

    def test_saved_page_is_one_trace_with_its_steps_then_unchanged(self):
        before = points("parser.tasks")
        self.queue(GIG)
        self.run_site(Site({GIG: PAGES[GIG]}))
        (page,) = self.pages()
        self.assertEqual(
            ["take task", "fetch page", "parse page", "save records"], self.children(page)
        )
        attributes = page.attributes
        self.assertEqual("fiverr", attributes["parser.platform"])
        self.assertEqual("gig", attributes["parser.task.kind"])
        self.assertEqual(GIG, attributes["url.full"])
        self.assertEqual(1, attributes["parser.task.attempt"])
        self.assertEqual("done", attributes["parser.outcome"])
        self.assertGreater(attributes["parser.versions"], 0)
        self.assertEqual(StatusCode.UNSET, page.status.status_code)
        # The same content again: saved, no new version.
        SPANS.clear()
        self.db.execute("UPDATE queue SET ready_at=0 WHERE url=?", (GIG,))
        self.db.commit()
        self.run_site(Site({GIG: PAGES[GIG]}))
        (page,) = self.pages()
        self.assertEqual("unchanged", page.attributes["parser.outcome"])
        self.assertEqual(0, page.attributes["parser.versions"])
        after = points("parser.tasks")
        labels = {"parser.platform": "fiverr", "parser.task.kind": "gig"}
        self.assertEqual(1, delta(before, after, **labels, **{"parser.outcome": "done"}))
        self.assertEqual(1, delta(before, after, **labels, **{"parser.outcome": "unchanged"}))

    def test_gone_page_is_unavailable_not_an_error(self):
        self.queue(GIG)
        self.run_site(Site({}))
        (page,) = self.pages()
        self.assertEqual("unavailable", page.attributes["parser.outcome"])
        self.assertEqual(404, page.attributes["http.response.status_code"])
        self.assertEqual(StatusCode.UNSET, page.status.status_code)

    def test_failed_page_is_a_retry_with_its_error(self):
        before = points("parser.tasks")
        self.queue(GIG)
        self.run_site(Site({}, HTTPFailure("HTTP 503", body=b"busy", status_code=503)))
        (page,) = self.pages()
        self.assertEqual("retry", page.attributes["parser.outcome"])
        self.assertEqual("503", page.attributes["error.type"])
        self.assertEqual(StatusCode.ERROR, page.status.status_code)
        after = points("parser.tasks")
        labels = {
            "parser.platform": "fiverr",
            "parser.task.kind": "gig",
            "parser.outcome": "retry",
            "error.type": "503",
        }
        self.assertEqual(1, delta(before, after, **labels))

    def test_busy_gateway_is_postponed_not_an_error(self):
        before = points("parser.tasks")
        self.queue(GIG)
        self.run_site(Site({}, GatewayBusy("rate_limited", 0)), max_requests=1)
        (page,) = self.pages()
        self.assertEqual("postponed", page.attributes["parser.outcome"])
        self.assertEqual("gateway_unavailable", page.attributes["parser.wait.reason"])
        self.assertEqual("rate_limited", page.attributes["parser.gateway.error"])
        self.assertNotIn("error.type", page.attributes)
        self.assertEqual(StatusCode.UNSET, page.status.status_code)
        (fetching,) = [s for s in SPANS.get_finished_spans() if s.name == "fetch page"]
        self.assertEqual(StatusCode.UNSET, fetching.status.status_code)
        self.assertEqual((), tuple(fetching.events))
        labels = {"parser.platform": "fiverr", "parser.task.kind": "gig"}
        after = points("parser.tasks")
        self.assertEqual(1, delta(before, after, **labels, **{"parser.outcome": "postponed"}))

    def test_gateway_failure_names_the_gateway_code(self):
        self.queue(GIG)
        self.run_site(Site({}, refusal(502, {"error": "captcha_unsolved", "outcome": "failed"})))
        (page,) = self.pages()
        self.assertEqual("retry", page.attributes["parser.outcome"])
        self.assertEqual("captcha_unsolved", page.attributes["error.type"])
        (fetching,) = [s for s in SPANS.get_finished_spans() if s.name == "fetch page"]
        self.assertEqual(StatusCode.ERROR, fetching.status.status_code)
        self.assertEqual("exception", fetching.events[0].name)

    def test_queue_size_and_durations_are_metrics(self):
        self.queue(GIG)
        collector = shared.Collector(
            collect.site(page=Site({GIG: PAGES[GIG]}).get), self.database, self.root / "state"
        )
        collector.run(until_idle=True)
        # The gauges show the last reading of the queues; the thread reads them every 15 s.
        telemetry.read_queues()
        sizes = points("parser.queue.size")
        done = {
            "parser.platform": "fiverr",
            "parser.task.kind": "gig",
            "parser.queue.status": "done",
        }
        self.assertIn(frozenset(done.items()), sizes)
        # The gig is done until its refresh: nothing of it is ready now.
        ready = points("parser.queue.ready")
        self.assertNotIn(
            frozenset({"parser.platform": "fiverr", "parser.task.kind": "gig"}.items()), ready
        )
        durations = points("parser.task.duration")
        self.assertTrue(
            any(dict(key).get("parser.outcome") == "done" for key in durations), durations
        )
        self.assertTrue(points("parser.records.saved"))

    def test_task_duration_buckets_are_seconds(self):
        self.queue(GIG)
        self.run_site(Site({GIG: PAGES[GIG]}))
        data = METRICS.get_metrics_data()
        bounds = [
            tuple(point.explicit_bounds)
            for resource in data.resource_metrics
            for scope in resource.scope_metrics
            for metric in scope.metrics
            if metric.name == "parser.task.duration"
            for point in metric.data.data_points
        ]
        self.assertTrue(bounds)
        expected = (0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 16, 32, 64, 128)
        self.assertEqual({expected}, set(bounds))

    def test_take_span_lies_inside_the_page(self):
        self.queue(GIG)
        started = time.time_ns()
        self.run_site(Site({GIG: PAGES[GIG]}))
        (page,) = self.pages()
        take = next(
            s
            for s in SPANS.get_finished_spans()
            if s.name == "take task" and s.parent.span_id == page.context.span_id
        )
        self.assertGreaterEqual(take.start_time, started)
        self.assertEqual(page.start_time, take.start_time)
        self.assertLessEqual(take.end_time, page.end_time)


if __name__ == "__main__":
    unittest.main()
