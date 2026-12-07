import time
import uuid

from . import telemetry
from .model import ParseError
from .gateway import GatewayBusy, HTTPFailure
from .model import validate_url


def wait_for_gateway(stop_requested, seconds):
    """Wait the gateway's retry_after with no task claim, checking a cooperative stop."""
    deadline = time.monotonic() + seconds
    with telemetry.waiting("шлюз занят", seconds):
        while (remaining := deadline - time.monotonic()) > 0:
            if stop_requested is not None and stop_requested():
                return False
            time.sleep(min(0.2, remaining))
    return True


@telemetry.worker("очередь")
def collect(
    store,
    adapter,
    get,
    *,
    query="",
    max_requests=20,
    fresh=False,
    retry_failed=False,
    details=True,
    emit=None,
    source_url=None,
    kind="listing",
    run_id=None,
    task_kinds=None,
    followup_policy=None,
    stop_requested=None,
):
    """One worker over one run of the shared queue; get(url) is the site adapter's fetch."""
    if task_kinds is not None and (
        not task_kinds or any(kind not in ("listing", "detail") for kind in task_kinds)
    ):
        raise ValueError("invalid_task_kinds")
    source = source_url or adapter.start_url(query)
    validate_url(source, adapter.DOMAINS)
    run_id = store.start(
        adapter.NAME,
        source,
        fresh=fresh,
        retry_failed=retry_failed,
        scope="detail" if kind == "detail" else "full" if details else "discovery",
        kind=kind,
        **({"run_id": run_id} if run_id is not None else {}),
    )
    store.reset_running([run_id])
    owner = uuid.uuid4().hex
    processed = 0
    try:
        while processed < max_requests:
            if stop_requested is not None and stop_requested():
                break
            summary = store.summary(run_id)
            telemetry.progress(summary)
            if summary["status"] == "complete":
                break
            task = store.claim(
                run_id,
                owner,
                **({"kinds": task_kinds} if task_kinds is not None else {}),
            )
            if not task:
                # The rest waits for its retry pause; a later run takes it.
                break
            acquired = acquire_task(adapter, get, task)
            save_task(
                store,
                adapter,
                task,
                acquired,
                details=details,
                followup_policy=followup_policy,
                emit=emit,
            )
            if isinstance(acquired.error, GatewayBusy):
                if not wait_for_gateway(stop_requested, acquired.error.retry_after_seconds):
                    break
                continue
            processed += 1
    finally:
        store.release(owner)
    summary = store.summary(run_id)
    summary["requests_this_invocation"] = processed
    return summary


class Acquisition:
    """One fetched/parsed response, retained until the queue owner commits it."""

    def __init__(self):
        self.body = None
        self.status = 0
        self.url = None  # where the answer came from after redirects
        self.page = None
        self.error = None


def acquire_task(adapter, get, task):
    """Fetch one task through the site adapter and parse it; errors are kept, not raised."""
    result = Acquisition()
    telemetry.task_started(adapter.NAME, task)
    body, status = None, 0
    try:
        response = get(task["url"])
        body, status = response.body, response.status
        result.url = response.url
        telemetry.stage("разбор страницы")
        page = adapter.parse(body, response.url, task["kind"])
        telemetry.check(
            "page_contract",
            "recognized_page",
            dict(
                records=len(page.records),
                followups=len(page.followups),
                complete=page.complete,
            ),
            markers=(),
            passed=True,
        )
        telemetry.stage(
            "сохранение страницы",
            parsed_records=len(page.records),
            discovered_requests=len(page.followups),
        )
    except Exception as exc:
        result.error = exc
        result.url = result.url or getattr(exc, "url", None)
    result.body, result.status = body, status
    if result.error is None:
        result.page = page
    return result


def save_task(store, adapter, task, result, *, details=True, followup_policy=None, emit=None):
    """The queue owner applies selection and commits; workers never share SQLite."""
    body, status, page = result.body, result.status, result.page
    try:
        if result.error is not None:
            raise result.error
        if followup_policy is not None:
            page.followups = followup_policy(page, task)
        if not details:
            page.followups = [r for r in page.followups if r.kind == "listing"]
        for request in page.followups:
            validate_url(request.url, adapter.DOMAINS)
        store.finish(task, page, body, status_code=status)
        telemetry.stage("страница сохранена")
        if emit:
            emit(
                dict(
                    event="saved",
                    platform=adapter.NAME,
                    url=task["url"],
                    records=len(page.records),
                    discovered=len(page.followups),
                )
            )
        return True
    except GatewayBusy as exc:
        store.defer_maintenance(task, ready_at=time.time() + exc.retry_after_seconds)
        return False
    except HTTPFailure as exc:
        telemetry.task_error(exc, status=exc.status_code)
        store.fail(
            task,
            str(exc),
            gone=str(exc) in getattr(adapter, "GONE_ERRORS", ()),
            body=exc.body,
            status_code=exc.status_code,
        )
    except ParseError as exc:
        telemetry.check("page_contract", "recognized_page", "rejected_page", passed=False)
        telemetry.task_error(exc, status=status)
        store.fail(
            task,
            str(exc),
            gone=str(exc) in getattr(adapter, "GONE_ERRORS", ()),
            body=body,
            status_code=status,
        )
    except Exception as exc:
        # Network errors can contain a proxy URL with lease credentials.
        # Persist type only; raw exception text never reaches logs/DB.
        telemetry.task_error(exc, status=status)
        store.fail(task, type(exc).__name__)
    return False
