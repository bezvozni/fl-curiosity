import time
import uuid

from . import telemetry
from .model import BlockedError, ParseError
from .transport import HTTPFailure, HubMaintenance, HubTransport, validate_url


def wait_for_maintenance(stop_requested=None, seconds=HubMaintenance.retry_after_seconds):
    """Wait with no task claim, checking a cooperative stop between short sleeps."""
    deadline = time.monotonic() + seconds
    with telemetry.waiting("обслуживание VPN Hub", seconds):
        while (remaining := deadline - time.monotonic()) > 0:
            if stop_requested is not None and stop_requested():
                return False
            time.sleep(min(0.2, remaining))
    return True


@telemetry.worker("очередь")
def collect(
    store,
    adapter,
    transport,
    *,
    query="",
    max_requests=20,
    fresh=False,
    retry_failed=False,
    details=True,
    pause=1.0,
    emit=None,
    source_url=None,
    kind="listing",
    run_id=None,
    task_kinds=None,
    followup_policy=None,
    workers=1,
    transport_factory=None,
    stop_requested=None,
):
    if type(workers) is not int or not 1 <= workers <= 64:
        raise ValueError("invalid_worker_count")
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
    if workers != 1:
        from .parallel import execute_queue

        if transport_factory is None:
            raise ValueError("parallel_requires_transport_factory")
        stats = execute_queue(
            store,
            adapter,
            [run_id],
            workers=workers,
            transport_factory=transport_factory,
            max_requests=max_requests,
            pause=pause,
            details=details,
            phase=(
                "details"
                if task_kinds is not None and set(task_kinds) == {"detail"}
                else (
                    "discovery"
                    if task_kinds is not None and set(task_kinds) == {"listing"}
                    else "all"
                )
            ),
            followup_policy=followup_policy,
            emit=emit,
            stop_requested=stop_requested,
        )
        result = store.summary(run_id)
        result.update(stats)
        return result
    owner = uuid.uuid4().hex
    processed = 0
    try:
        while processed < max_requests:
            if stop_requested is not None and stop_requested():
                break
            summary = store.summary(run_id)
            telemetry.progress(summary)
            if summary["status"] == "complete" or summary["status"] == "blocked":
                break
            if (
                summary["status"] == "failed"
                and not summary["tasks"].get("pending")
                and not summary["tasks"].get("running")
            ):
                break
            task = store.claim(
                run_id,
                owner,
                seconds=getattr(transport, "claim_seconds", 120),
                **({"kinds": task_kinds} if task_kinds is not None else {}),
            )
            if not task:
                if task_kinds is not None:
                    break
                # Another worker can own a task; never report its work complete.
                if summary["tasks"].get("running"):
                    break
                with telemetry.waiting("повторная проверка готовности очереди", 1):
                    time.sleep(1)
                continue
            acquired = acquire_task(adapter, transport, task)
            save_task(
                store,
                adapter,
                task,
                acquired,
                details=details,
                followup_policy=followup_policy,
                emit=emit,
            )
            if isinstance(acquired.error, HubMaintenance):
                if not wait_for_maintenance(stop_requested):
                    break
                continue
            processed += 1
            if pause and processed < max_requests:
                with telemetry.waiting("между заданиями", pause):
                    time.sleep(pause)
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
        self.page = None
        self.error = None


def acquire_task(adapter, transport, task):
    if isinstance(transport, HubTransport):
        # The queue owns retries; never spend its 120-second claim in a 600-second SDK wait.
        transport.maintenance_wait_seconds = 0
    result = Acquisition()
    telemetry.task_started(adapter.NAME, task)
    body, status = None, 0
    try:
        body, status, effective_url = transport.get(task["url"])
        telemetry.stage("разбор страницы")
        page = adapter.parse(body, effective_url, task["kind"])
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
    except HubMaintenance as exc:
        store.defer_maintenance(task, ready_at=time.time() + exc.retry_after_seconds)
        return False
    except HTTPFailure as exc:
        telemetry.task_error(exc, status=exc.status_code)
        store.fail(
            task,
            str(exc),
            body=exc.body,
            status_code=exc.status_code,
            blocked=exc.blocked,
            permanent=exc.permanent,
        )
    except (BlockedError, ParseError) as exc:
        telemetry.check("page_contract", "recognized_page", "rejected_page", passed=False)
        telemetry.task_error(exc, status=status)
        store.fail(
            task,
            str(exc),
            body=body,
            status_code=status,
            blocked=isinstance(exc, BlockedError),
            permanent=True,
        )
    except Exception as exc:
        # Network errors can contain a proxy URL with lease credentials.
        # Persist type only; raw exception text never reaches logs/DB.
        telemetry.task_error(exc, status=status)
        store.fail(task, type(exc).__name__)
    return False
