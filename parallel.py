"""Bounded HTTP workers over the existing queue, with one transactional writer.

Workers own their Hub transport/cookies/lease. The controller alone claims tasks,
applies followup selection and writes SQLite/manifests. A worker receives its next
task only after the preceding result was committed, keeping telemetry contextual.
"""

import math
import queue
import threading
import time
from types import SimpleNamespace
import uuid

from . import telemetry
from .runner import Acquisition, acquire_task, save_task
from .store import LostClaim
from .model import BlockedError, ParseError
from .transport import HTTPFailure, HubMaintenance, HubTransport

CLAIM_RENEWAL_INTERVAL_SECONDS = 30


class AdmissionStopped(Exception):
    pass


class FetchPool:
    def __init__(
        self,
        workers,
        factory,
        pause,
        before_request,
        stop,
        *,
        halt_on_error=True,
        recycle_on_error=False,
    ):
        self.inputs = [queue.Queue() for _ in range(workers)]
        self.results = queue.Queue()
        self.threads = []
        self.factory = factory
        self.pause = pause
        self.before_request = before_request
        self.stop = stop
        self.gate = threading.Lock()
        self.last_start = None
        self.solves = 0
        self.used = 0
        self.close_errors = []
        self.parent = telemetry.CURRENT.get()
        self.halted_by_error = False
        self.halt_on_error = halt_on_error
        self.recycle_on_error = recycle_on_error

    def __enter__(self):
        try:
            for index in range(len(self.inputs)):
                thread = threading.Thread(
                    target=self.worker, args=(index,), name=f"upwork-{index+1}"
                )
                thread.start()
                self.threads.append(thread)
        except BaseException as error:
            self.__exit__(type(error), error, None)
            raise
        return self

    def paced_get(self, transport, url):
        with self.gate:
            if self.last_start is not None and self.before_request is None:
                deadline = self.last_start + self.pause
                # Windows waits may return before the requested duration. Use a
                # high-resolution monotonic clock and recheck admission every time.
                while (remaining := deadline - time.perf_counter()) > 0:
                    with telemetry.waiting("общая пауза между запросами", remaining):
                        if self.stop.wait(remaining):
                            raise AdmissionStopped()
            if self.stop.is_set():
                raise AdmissionStopped()
            if self.before_request is not None:
                self.before_request()
            if self.stop.is_set():
                raise AdmissionStopped()
            self.last_start = time.perf_counter()
        return transport.get(url)

    def worker(self, index):
        transport = None
        with telemetry.parallel_worker(self.parent, f"queue:{index+1}") as observation:
            try:
                while True:
                    job = self.inputs[index].get()
                    if job is None:
                        break
                    adapter, task = job
                    try:
                        if transport is None:
                            transport = self.factory()
                            if isinstance(transport, HubTransport):
                                transport.maintenance_wait_seconds = 0
                            with self.gate:
                                self.used += 1
                        paced = SimpleNamespace(get=lambda url: self.paced_get(transport, url))
                        acquired = acquire_task(adapter, paced, task)
                    except BaseException as error:
                        acquired = Acquisition()
                        acquired.error = error
                    terminal = isinstance(acquired.error, (BlockedError, ParseError)) or (
                        isinstance(acquired.error, HTTPFailure)
                        and (acquired.error.blocked or acquired.error.permanent)
                    )
                    if terminal and self.halt_on_error:
                        self.halted_by_error = True
                        self.stop.set()
                    if (
                        acquired.error is not None
                        and self.recycle_on_error
                        and transport is not None
                    ):
                        with self.gate:
                            self.solves += getattr(transport, "solves", 0)
                        try:
                            transport.close()
                        except BaseException as error:
                            self.close_errors.append(error)
                        transport = None
                    self.results.put((index, task, acquired, observation))
            finally:
                if transport is not None:
                    with self.gate:
                        self.solves += getattr(transport, "solves", 0)
                    try:
                        transport.close()
                    except BaseException as error:
                        self.close_errors.append(error)

    def __exit__(self, *args):
        if args[0] is not None:
            self.stop.set()
        for jobs in self.inputs:
            jobs.put(None)
        for thread in self.threads:
            thread.join()


def execute_queue(
    store,
    adapter,
    run_ids,
    *,
    workers,
    transport_factory,
    max_requests,
    pause=0,
    phase="all",
    details=True,
    followup_policy=None,
    before_request=None,
    after_task=None,
    emit=None,
    stop_requested=None,
    stop_after=None,
    next_kind="listing",
    continue_on_error=False,
    on_maintenance=None,
):
    """Execute multiple source queues with global budgets and isolated HTTP state.

    Stop admission on a blocked/permanently failed task by default. Already active work is
    drained and saved before transports close; no live lease is switched or killed.
    """
    if (
        type(workers) is not int
        or not 1 <= workers <= 64
        or type(max_requests) is not int
        or max_requests < 1
        or not math.isfinite(pause)
        or pause < 0
        or phase not in ("all", "discovery", "details", "interleaved")
        or stop_after is not None
        and (type(stop_after) is not int or stop_after < 1)
        or next_kind not in ("listing", "detail")
        or type(continue_on_error) is not bool
    ):
        raise ValueError("invalid_parallel_collection_limits")
    run_ids = list(dict.fromkeys(run_ids))
    if not run_ids:
        raise ValueError("parallel_run_ids_required")
    stop = threading.Event()
    prefix = uuid.uuid4().hex
    owners = [f"{prefix}:{index}" for index in range(workers)]
    free = list(range(workers))
    active = {}
    lost = set()
    admitted = processed = saved_details = lost_claims = 0
    source_index = 0
    stop_reason = None
    fatal = None
    reported = None
    maintenance_until = 0
    claim_seconds = 600 + math.ceil(workers * pause)
    next_renewal = time.monotonic() + CLAIM_RENEWAL_INTERVAL_SECONDS

    def renew_active():
        nonlocal next_renewal
        if time.monotonic() >= next_renewal:
            for index, task in active.items():
                if index in lost:
                    continue
                try:
                    store.renew(task, seconds=claim_seconds)
                except LostClaim:
                    # The queue already gave this task back; its result is dropped on
                    # arrival and the task is fetched again later. The rest go on.
                    lose(index, task)
            next_renewal = time.monotonic() + CLAIM_RENEWAL_INTERVAL_SECONDS

    def lose(index, task):
        nonlocal lost_claims
        lost.add(index)
        lost_claims += 1
        telemetry.stage("потерян claim задания", task_id=task["id"], kind=task["kind"])

    def has_terminal_error():
        return any(
            store.db.execute(
                "SELECT 1 FROM tasks WHERE run_id=? AND status IN ('blocked','failed') LIMIT 1",
                (run_id,),
            ).fetchone()
            for run_id in run_ids
        )

    def claim(index):
        nonlocal source_index
        selected = {
            "all": ("listing", "detail"),
            "discovery": ("listing",),
            "details": ("detail",),
            "interleaved": (next_kind,),
        }[phase]
        options = [selected]
        if phase == "interleaved":
            options.append(("detail" if next_kind == "listing" else "listing",))
        for kinds in options:
            for offset in range(len(run_ids)):
                position = (source_index + offset) % len(run_ids)
                task = store.claim(
                    run_ids[position],
                    owners[index],
                    seconds=claim_seconds,
                    kinds=kinds,
                )
                if task:
                    source_index = (position + 1) % len(run_ids)
                    return task
        return None

    def retry_pending():
        kinds = (
            ("listing",)
            if phase == "discovery"
            else (("detail",) if phase == "details" else ("listing", "detail"))
        )
        return any(
            store.db.execute(
                "SELECT 1 FROM tasks WHERE run_id=? AND status='pending' AND kind IN ("
                + ",".join("?" for _ in kinds)
                + ") LIMIT 1",
                (run_id, *kinds),
            ).fetchone()
            for run_id in run_ids
        )

    try:
        with FetchPool(
            workers,
            transport_factory,
            pause,
            before_request,
            stop,
            halt_on_error=not continue_on_error,
            recycle_on_error=continue_on_error,
        ) as pool:
            while True:
                # STOP closes admission, but started HTTP/solver owners still
                # drain. Their claims must remain live until results are saved.
                renew_active()
                if pool.halted_by_error and stop_reason is None:
                    stop_reason = "task_error"
                if stop_requested is not None and stop_requested():
                    stop_reason = "stop_file"
                    stop.set()
                if not continue_on_error and not stop.is_set() and has_terminal_error():
                    stop_reason = "task_error"
                    stop.set()
                if stop_after is not None and saved_details >= stop_after:
                    stop_reason = "detail_capture_limit"
                    stop.set()
                while (
                    free
                    and admitted < max_requests
                    and not stop.is_set()
                    and time.time() >= maintenance_until
                ):
                    renew_active()
                    # Reserve every in-flight detail against stop_after. A failed
                    # capture returns that capacity; concurrent success cannot overshoot.
                    detail_inflight = sum(t["kind"] == "detail" for t in active.values())
                    if stop_after is not None and saved_details + detail_inflight >= stop_after:
                        break
                    index = free[-1]
                    task = claim(index)
                    if task is None:
                        break
                    free.pop()
                    active[index] = task
                    admitted += 1
                    pool.inputs[index].put((adapter, task))
                    if phase == "interleaved":
                        next_kind = "detail" if next_kind == "listing" else "listing"
                state = (len(active), admitted, processed)
                if state != reported:
                    telemetry.stage("параллельная очередь", workers=workers, in_flight=len(active))
                    reported = state
                if not active:
                    if stop.is_set() or admitted >= max_requests or not retry_pending():
                        break
                    reason = (
                        "обслуживание VPN Hub"
                        if time.time() < maintenance_until
                        else "готовность отложенного задания"
                    )
                    with telemetry.waiting(reason, 0.2):
                        time.sleep(0.2)
                    continue
                try:
                    index, task, acquired, observation = pool.results.get(timeout=0.2)
                except queue.Empty:
                    continue
                if index in lost:
                    # Saving would overwrite whoever owns the task now.
                    lost.discard(index)
                elif isinstance(acquired.error, AdmissionStopped):
                    store.release(owners[index])
                elif acquired.error is not None and not isinstance(acquired.error, Exception):
                    fatal = acquired.error
                    stop.set()
                    store.release(owners[index])
                else:
                    try:
                        store.renew(task, seconds=claim_seconds)
                    except LostClaim:
                        lose(index, task)
                        lost.discard(index)
                        del active[index]
                        free.append(index)
                        continue
                    with telemetry.use_observation(observation):
                        saved = save_task(
                            store,
                            adapter,
                            task,
                            acquired,
                            details=details,
                            followup_policy=followup_policy,
                            emit=emit,
                        )
                        saved_details += int(saved and task["kind"] == "detail")
                        if isinstance(acquired.error, HubMaintenance):
                            admitted -= 1
                            maintenance_until = time.time() + acquired.error.retry_after_seconds
                            if on_maintenance is not None:
                                try:
                                    # Visibility only: a failing observer never changes the queue.
                                    on_maintenance(acquired.error)
                                except Exception:
                                    pass
                        else:
                            processed += 1
                            if after_task is not None:
                                after_task(task, next_kind)
                del active[index]
                free.append(index)
            if fatal is not None:
                raise fatal
        if pool.close_errors:
            raise pool.close_errors[0]
        return dict(
            requests_this_invocation=processed,
            details_this_invocation=saved_details,
            solves_this_invocation=pool.solves,
            workers=workers,
            workers_used=pool.used,
            lost_claims=lost_claims,
            stop_reason=stop_reason or ("request_budget" if admitted >= max_requests else None),
            next_kind=next_kind,
        )
    finally:
        stop.set()
        for owner in owners:
            store.release(owner)
