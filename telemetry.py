"""Opt-in parser observations over the shared SDK; never changes acquisition policy.

Library calls stay silent. ``python -m fl_curiosity.monitored MODULE ...`` opens an
observation scope around an existing CLI. Counters and explicit public domain
projections leave the parser; responses, credentials and raw exceptions never do.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import wraps
import importlib.util
import inspect
from pathlib import Path
import threading
import time

CURRENT = ContextVar("parser_telemetry", default=None)
SDK = Path("D:/coding-agents/web-monitors/kit/track.py")


def reporter(project):
    from . import instance

    if instance.is_test():
        # A test version shows up as its own project, never as the main collector.
        project = f"{project}-test-{instance.name()}"
    spec = importlib.util.spec_from_file_location("parser_shared_track", SDK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Reporter(project)


# Monitors outside this repository (web-monitors) recognise workers by the command
# under the package's former name, so telemetry keeps publishing it.
PACKAGE = "fl_curiosity"
LEGACY_COMMAND_PACKAGE = "fl_parsing"


def reported_command(command):
    package, dot, rest = str(command).partition(".")
    if package == PACKAGE:
        return LEGACY_COMMAND_PACKAGE + dot + rest
    return command


class Observation:
    def __init__(self, publisher, command, project, worker_name="collector", parent=None):
        self.worker_name = worker_name
        self.parent = parent
        self.publisher = publisher
        self.project = project
        self.lock = threading.RLock()
        self.values = {
            "role": "collection",
            "command": reported_command(command),
            "module": command,
            "requests": 0,
            "request_errors": 0,
            "task_errors": 0,
            "bytes": 0,
            "saves": 0,
            "saved_records": None,
        }
        if project == "upwork":
            self.values.update(
                semantic_version=1, last_errors=[], last_save=None, cycle=None, wait=None
            )

    def send(self, method, *args, **kwargs):
        # Monitoring failure must never change parser results or exceptions.
        try:
            return getattr(self.publisher, method)(*args, **kwargs)
        except Exception:
            return False

    def snapshot(self, **values):
        with self.lock:
            self.values.update(values)
            self.send("event", "state_snapshot", worker=self.worker_name, **self.values)

    def add(self, **values):
        with self.lock:
            for key, count in values.items():
                self.values[key] = (self.values.get(key) or 0) + count
            self.send("event", "state_snapshot", worker=self.worker_name, **self.values)

        if self.parent is not None:
            self.parent.add(**values)

    def stage(self, name, **values):
        with self.lock:
            self.values.update(values, stage=name)
            self.send("step", name, worker=self.worker_name, **self.values)


def now():
    return datetime.now(timezone.utc).isoformat()


def task_started(platform, task):
    observation = CURRENT.get()
    if observation is None or platform != "upwork":
        return
    from .upwork.observations import public_page

    observation.stage(
        "получение страницы",
        page_context=public_page(task["url"]),
        task_kind=task["kind"],
        task_id=task["id"],
        attempt=task["attempts"],
        operation="collect_page",
        http_status=None,
        effective_page=None,
        check=None,
        response_bytes=None,
        wait=None,
        checks=[],
        parsed_records=None,
        discovered_requests=None,
    )


def stage(name, **values):
    observation = CURRENT.get()
    if observation and observation.project == "upwork":
        observation.stage(name, **values)


def check(name, expected, actual, *, markers=(), passed=True):
    observation = CURRENT.get()
    if observation and observation.project == "upwork":
        # Callers provide only fixed detector literals and numeric/contract results.
        value = dict(
            name=name,
            expected=expected,
            actual=actual,
            markers=list(markers)[:12],
            outcome="passed" if passed else "failed",
            at=now(),
        )
        observation.snapshot(
            check=value, checks=(observation.values.get("checks", []) + [value])[-8:]
        )
        observation.send("event", "check", worker=observation.worker_name, **observation.values)


def http_response(status, url, size):
    observation = CURRENT.get()
    if observation and observation.project == "upwork":
        from .upwork.observations import public_page

        observation.snapshot(
            http_status=status, effective_page=public_page(url), response_bytes=size
        )
        observation.send(
            "event", "http_response", worker=observation.worker_name, **observation.values
        )


def task_error(error, *, status=None):
    observation = CURRENT.get()
    if observation and observation.project == "upwork":
        from .upwork.observations import safe_reason

        with observation.lock:
            # Zero in the transport means no response, not an actual HTTP status.
            status = status if type(status) is int and 100 <= status <= 599 else None
            value = dict(
                at=now(),
                reason=safe_reason(error),
                error_type=type(error).__name__,
                http_status=status,
                page_context=observation.values.get("page_context"),
                effective_page=observation.values.get("effective_page"),
                response_bytes=observation.values.get("response_bytes"),
                task_kind=observation.values.get("task_kind"),
                task_id=observation.values.get("task_id"),
                attempt=observation.values.get("attempt"),
                cycle=observation.values.get("cycle"),
                stage=observation.values.get("stage"),
                check=observation.values.get("check"),
                checks=observation.values.get("checks", []),
            )
            observation.snapshot(
                http_status=status, last_errors=(observation.values["last_errors"] + [value])[-5:]
            )
            if observation.parent is not None:
                with observation.parent.lock:
                    observation.parent.snapshot(
                        last_errors=(observation.parent.values["last_errors"] + [value])[-5:]
                    )


@contextmanager
def waiting(reason, seconds):
    observation = CURRENT.get()
    if observation is None or observation.project != "upwork":
        yield
        return
    # Wall time explains the schedule; the caller's monotonic clock owns actual sleeping.
    from datetime import timedelta

    started = datetime.now(timezone.utc)
    wait = dict(
        reason=reason,
        seconds=seconds,
        since=started.isoformat(),
        next_at=(started + timedelta(seconds=seconds)).isoformat(),
    )
    with observation.lock:
        previous = observation.values.get("stage", "сбор")
        observation.snapshot(wait=wait)
    context = observation.send("waiting", reason, worker=observation.worker_name)
    try:
        context.__enter__()
    except Exception:
        context = None
    try:
        yield
    finally:
        if context is not None:
            try:
                context.__exit__(None, None, None)
            except Exception:
                pass
        observation.stage(previous, wait=None)


@contextmanager
def observe(project, command, publisher=None):
    try:
        observation = Observation(publisher or reporter(project), command, project)
    except Exception:
        # An absent SDK or collector cannot prevent the requested parser command.
        yield None
        return
    token = CURRENT.set(observation)
    observation.send("step", "сбор", worker=observation.worker_name, **observation.values)
    try:
        yield observation
    except BaseException as error:
        code = error.code if isinstance(error, SystemExit) else None
        if isinstance(error, SystemExit) and code in (None, 0):
            observation.send("done", worker=observation.worker_name, **observation.values)
        else:
            observation.send(
                "failed", type(error).__name__, worker=observation.worker_name, **observation.values
            )
        raise
    else:
        observation.send("done", worker=observation.worker_name, **observation.values)
    finally:
        CURRENT.reset(token)
        observation.send("close")


def progress(result):
    """Keep queue/domain counters separate from per-invocation acquisition totals."""
    observation = CURRENT.get()
    if observation is None or not isinstance(result, dict):
        return
    values = {}
    for key in (
        "status",
        "complete",
        "phase_complete",
        "stop_reason",
        "items_total",
        "saved_gigs",
        "failed_gigs",
        "unavailable_gigs",
        "pending_gigs",
        "requests_this_invocation",
        "details_this_invocation",
        "observed_records",
    ):
        value = result.get(key)
        if value is None or type(value) in (bool, int, float):
            if key in result:
                values[key] = value
        elif key == "status" and value in ("complete", "blocked", "failed", "pending"):
            values[key] = value
        # stop_reason can contain provider text; retain only contract identifiers.
        elif key == "stop_reason" and isinstance(value, str) and value.replace("_", "").isalnum():
            values[key] = value[:80]
    tasks = result.get("tasks")
    if isinstance(tasks, dict):
        for name in ("pending", "running", "done", "failed", "blocked"):
            if type(tasks.get(name, 0)) is int:
                values["queue_" + name] = tasks.get(name, 0)
    observation.snapshot(**values)


def worker(stage):
    """Observe a phase without replacing its return value or error semantics."""

    def decorate(function):
        if inspect.iscoroutinefunction(function):

            @wraps(function)
            async def asynchronous(*args, **kwargs):
                observation = CURRENT.get()
                if observation:
                    observation.stage(stage)
                result = await function(*args, **kwargs)
                progress(result)
                return result

            return asynchronous

        @wraps(function)
        def synchronous(*args, **kwargs):
            observation = CURRENT.get()
            if observation:
                observation.stage(stage)
            result = function(*args, **kwargs)
            progress(result)
            return result

        return synchronous

    return decorate


def http_request(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        observation = CURRENT.get()
        if observation is None:
            return function(*args, **kwargs)
        worker_id = "http:" + str(threading.get_ident())
        started = time.monotonic()

        def values(**extra):
            with observation.lock:
                return {**observation.values, "role": "http", **extra}

        observation.send("step", "HTTP / ожидание маршрута", worker=worker_id, **values())
        observation.add(requests=1)
        try:
            result = function(*args, **kwargs)
        except BaseException as error:
            status = getattr(error, "status_code", None)
            status = status if type(status) is int and 100 <= status <= 599 else None
            observation.add(request_errors=1)
            observation.send(
                "failed",
                type(error).__name__,
                worker=worker_id,
                **values(http_status=status, blocked=getattr(error, "blocked", False) is True),
            )
            raise
        observation.add(bytes=len(result[0]))
        http_response(result[1], result[2], len(result[0]))
        observation.send(
            "done",
            worker=worker_id,
            **values(
                http_status=result[1],
                response_bytes=len(result[0]),
                elapsed_seconds=round(time.monotonic() - started, 3),
            ),
        )
        return result

    return wrapped


def committed(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        result = function(*args, **kwargs)
        observation = CURRENT.get()
        if observation:
            values = {"saves": 1}
            # Store.finish(self, task, page, body) commits the complete Page.
            if function.__name__ == "finish":
                page = args[2] if len(args) > 2 else kwargs["page"]
                values["saved_records"] = len(page.records)
            observation.add(**values)
            if observation.project == "upwork":
                from .upwork.observations import saved_records

                observation.snapshot(
                    last_save=dict(
                        at=now(),
                        page_context=observation.values.get("page_context"),
                        effective_page=observation.values.get("effective_page"),
                        http_status=observation.values.get("http_status"),
                        task_id=observation.values.get("task_id"),
                        records=len(page.records) if function.__name__ == "finish" else None,
                        record_sample=saved_records(page) if function.__name__ == "finish" else [],
                        cycle=observation.values.get("cycle"),
                    )
                )
            if observation.parent is not None and observation.project == "upwork":
                observation.parent.snapshot(last_save=observation.values["last_save"])
            observation.send("event", "saved", worker=observation.worker_name, **observation.values)
        return result

    return wrapped


def failed_task(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        result = function(*args, **kwargs)
        observation = CURRENT.get()
        if observation:
            observation.add(task_errors=1)
            observation.send(
                "event",
                "task_failed",
                worker=observation.worker_name,
                **{
                    **observation.values,
                    "blocked": kwargs.get("blocked", False) is True,
                    "http_status": kwargs.get("status_code") or None,
                },
            )
        return result

    return wrapped


@contextmanager
def use_observation(observation):
    token = CURRENT.set(observation)
    try:
        yield
    finally:
        CURRENT.reset(token)


@contextmanager
def parallel_worker(parent, name):
    """Separate page/error/save contexts; retain one publisher and aggregate counters."""
    if parent is None:
        yield None
        return
    observation = Observation(
        parent.publisher, parent.values["command"], parent.project, worker_name=name, parent=parent
    )
    observation.values.update(role="queue_worker", cycle=parent.values.get("cycle"))
    with use_observation(observation):
        observation.stage("ожидание задания")
        try:
            yield observation
        except BaseException as error:
            observation.send("failed", type(error).__name__, worker=name, **observation.values)
            raise
        else:
            if observation.values["task_errors"]:
                observation.send("failed", "task_failed", worker=name, **observation.values)
            else:
                observation.send("done", worker=name, **observation.values)
