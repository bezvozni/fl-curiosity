"""Keep the Upwork watch running: after any exit but STOP, write a report and start it again.

A crash, a fatal outcome or a lost gateway never ends collection by itself (Ars, 2026-12-06):
each exit leaves incidents/<time>-service-exit-<n>.json for agents and people, and the watch
starts again after a pause. Only the STOP file or a finished bounded run (--max-requests) ends it.
"""

from hashlib import sha256
import errno
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

from ..artifacts import absolute_path, run_lock, write_json
from ..artifacts import write_json as write_report
from .watch import arguments

# The checkout's own launcher, whatever the checkout folder is called (fl-curiosity-main on
# the PC); the earnings root above it stays the working directory.
CHECKOUT = Path(__file__).resolve().parents[1]
ROOT = CHECKOUT.parent
GATEWAY_HEALTH = (
    os.environ.get("REQUEST_GATEWAY_URL", "http://127.0.0.1:18890").rstrip("/") + "/v1/health"
)


def hub_ready():
    """A local gateway readiness read issues no session, lease or target request."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(GATEWAY_HEALTH, timeout=3) as response:
            raw = response.read(65537)
            if response.status != 200 or len(raw) > 65536:
                return False
            gw = json.loads(raw)
            return isinstance(gw, dict) and gw.get("ok") is True and gw.get("draining") is not True
    except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException):
        return False


def command(args):
    """Keep the native watch and all validated collection options as the sole child."""
    result = [
        sys.executable,
        "-X",
        "utf8",
        "-B",
        str(CHECKOUT / "run.py"),
        "--module",
        "fl_curiosity.monitored",
        "fl_curiosity.upwork.watch",
        "--db",
        str(absolute_path(args.db)),
        "--state",
        str(absolute_path(args.state)),
        "--results",
        str(absolute_path(args.results)),
        "--provider",
        args.provider,
        "--workers",
        str(args.workers),
        "--poll",
        str(args.poll),
        "--max-poll",
        str(args.max_poll),
        "--per-ip",
        str(args.per_ip),
    ]
    result.extend(("--refresh-days", str(args.refresh_days)))
    if args.max_requests is not None:
        result.extend(("--max-requests", str(args.max_requests)))
    if args.solve_challenges:
        result.append("--solve-challenges")
    return result


def worker_available(args):
    """Do not start another child while an older controller still owns its locks."""
    database = absolute_path(args.db)
    state = absolute_path(args.state)
    try:
        with (
            run_lock(database.parent / (database.name + ".details-worker")),
            run_lock(state / "controller"),
        ):
            return True
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            return False
        raise


def artifact_snapshot(path):
    try:
        with path.open("rb") as handle:
            raw = handle.read(1048577)
            info = os.fstat(handle.fileno())
    except FileNotFoundError:
        return None, None
    if len(raw) > 1048576:
        raise ValueError("upwork_service_checkpoint_too_large")
    fingerprint = (info.st_mtime_ns, info.st_size, sha256(raw).hexdigest())
    return fingerprint, raw


def outcome_after_exit(state, child_pid, previous_worker, previous_result):
    """Retain a fresh child outcome even when later cleanup changes its exit code."""
    outcome = None
    current, raw = artifact_snapshot(state / "worker.json")
    if current is not None and current != previous_worker:
        worker = json.loads(raw)
        if isinstance(worker, dict) and worker.get("pid") == child_pid:
            if worker.get("outcome") == "blocked" or worker.get("exit_code") == 2:
                outcome = "blocked"
            elif worker.get("outcome") in ("complete", "stopped") and worker.get("exit_code") == 0:
                outcome = worker["outcome"]
    current, raw = artifact_snapshot(state / "result.json")
    if current is not None and current != previous_result:
        result = json.loads(raw)
        if isinstance(result, dict) and result.get("fatal") is True:
            return "blocked"
    return outcome


# Re-trying a fatal outcome waits longer: it can be a full disk or a broken queue.
BLOCKED_RETRY_SECONDS = 900
FRAME = re.compile(rb'^\s*File "([^"]{1,400})", line (\d+), in ([\w<>.]{1,200})\s*$')
EXCEPTION = re.compile(rb"^([A-Za-z_][\w.]{0,200})(?::|$)")


def crash_frames(raw):
    """Traceback frames and exception types only: messages can carry proxy credentials."""
    frames = []
    errors = []
    for line in raw.splitlines():
        frame = FRAME.match(line)
        if frame:
            path, number, function = frame.groups()
            name = re.split(r"[\\/]", path.decode("utf-8", "replace"))[-1]
            frames.append(f"{name}:{int(number)}:{function.decode('ascii', 'replace')}")
            continue
        error = EXCEPTION.match(line)
        if error and (
            error.group(1).endswith((b"Error", b"Exception", b"Claim")) or b"." in error.group(1)
        ):
            errors.append(error.group(1).decode("ascii", "replace"))
    return frames[-40:], errors[-5:]


def read_from(path, offset, limit=262144):
    try:
        with path.open("rb") as handle:
            size = os.fstat(handle.fileno()).st_size
            handle.seek(max(offset, size - limit))
            return handle.read(limit)
    except FileNotFoundError:
        return b""


def json_or_none(path):
    _, raw = artifact_snapshot(path)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def exit_report(state, *, number, child_pid, code, outcome, seconds, stderr_from, clock):
    """One JSON file per exit: what ended, how, and where it stood. No raw messages."""
    frames, errors = crash_frames(read_from(state / "service.stderr.log", stderr_from))
    result = json_or_none(state / "result.json")
    picked = None
    if isinstance(result, dict):
        keys = (
            "fatal",
            "status",
            "head_cycles",
            "head_age_seconds",
            "incidents",
            "last_incident",
            "results_errors",
            "last_results_error",
            "counts_sampled_at",
        )
        picked = {key: result.get(key) for key in keys if key in result}
    report = dict(
        role="service",
        at=clock(),
        start_number=number,
        child_pid=child_pid,
        exit_code=code,
        outcome=outcome or "crashed",
        seconds_running=round(seconds, 1),
        exception_types=errors,
        traceback_frames=frames,
        worker=json_or_none(state / "worker.json"),
        result=picked,
        stderr_log=str(state / "service.stderr.log"),
    )
    folder = state / "incidents"
    stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime(clock()))
    path = folder / f"{stamp}-service-exit-{number}.json"
    try:
        write_report(path, report)
    except OSError:
        return None
    return path


def run_service(
    args,
    *,
    launch=subprocess.Popen,
    ready=hub_ready,
    sleep=time.sleep,
    monotonic=time.monotonic,
    clock=time.time,
):
    state = absolute_path(args.state)
    state.mkdir(parents=True, exist_ok=True)
    stop = state / "STOP"
    with run_lock(state / "service-owner"):
        receipt = dict(
            pid=os.getpid(),
            started_at=clock(),
            status="starting",
            restarts=0,
            child_pid=None,
            last_exit_code=None,
            next_retry_at=None,
        )

        def publish(**values):
            receipt.update(values)
            write_json(state / "service.json", receipt)

        def pause(seconds):
            deadline = monotonic() + seconds
            while not stop.exists():
                remaining = deadline - monotonic()
                if remaining <= 0:
                    return True
                sleep(min(1, remaining))
            return False

        delay = 30
        starts = 0
        child = None
        publish()
        try:
            while not stop.exists():
                if not ready():
                    publish(status="waiting_hub", next_retry_at=clock() + 5)
                    if not pause(5):
                        break
                    continue
                if stop.exists():
                    break
                if not worker_available(args):
                    publish(status="waiting_worker", next_retry_at=clock() + 30)
                    if not pause(30):
                        break
                    continue
                previous_worker, _ = artifact_snapshot(state / "worker.json")
                previous_result, _ = artifact_snapshot(state / "result.json")
                started_monotonic = monotonic()
                stderr_path = state / "service.stderr.log"
                stderr_from = stderr_path.stat().st_size if stderr_path.exists() else 0
                with (
                    (state / "service.stdout.log").open("ab") as stdout,
                    (state / "service.stderr.log").open("ab") as stderr,
                ):
                    child = launch(
                        command(args),
                        cwd=str(ROOT),
                        stdin=subprocess.DEVNULL,
                        stdout=stdout,
                        stderr=stderr,
                        creationflags=(subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0),
                    )
                    starts += 1
                    publish(
                        status="running",
                        child_pid=child.pid,
                        restarts=starts - 1,
                        next_retry_at=None,
                    )
                    while True:
                        try:
                            code = child.poll()
                            if code is not None:
                                break
                            if stop.exists() and receipt["status"] != "stopping":
                                publish(status="stopping")
                            sleep(1)
                        except KeyboardInterrupt:
                            # Only our durable signal is written. The watch drains its
                            # current operations and releases leases; never kill it.
                            stop.touch(exist_ok=True)
                            publish(status="stopping")
                publish(child_pid=None, last_exit_code=code)
                if stop.exists():
                    break
                outcome = outcome_after_exit(state, child.pid, previous_worker, previous_result)
                blocked = code == 2 or outcome == "blocked"
                if not blocked and (code == 0 or outcome in ("complete", "stopped")):
                    publish(status=outcome or "complete", next_retry_at=None)
                    return 0
                report = exit_report(
                    state,
                    number=starts,
                    child_pid=child.pid,
                    code=code,
                    outcome="blocked" if blocked else outcome,
                    seconds=monotonic() - started_monotonic,
                    stderr_from=stderr_from,
                    clock=clock,
                )
                if monotonic() - started_monotonic >= 300:
                    delay = 30
                wait = max(delay, BLOCKED_RETRY_SECONDS) if blocked else delay
                publish(
                    status="blocked_retrying" if blocked else "retrying",
                    next_retry_at=clock() + wait,
                    last_report=None if report is None else str(report),
                )
                if not pause(wait):
                    break
                delay = min(900, delay * 2)
            publish(status="stopped", next_retry_at=None)
            return 0
        except KeyboardInterrupt:
            stop.touch(exist_ok=True)
            if child is not None:
                while child.poll() is None:
                    try:
                        sleep(1)
                    except KeyboardInterrupt:
                        continue
            publish(status="stopped", child_pid=None, next_retry_at=None)
            return 0
        finally:
            publish(ended_at=clock())


def main(argv=None):
    return run_service(arguments(argv))


if __name__ == "__main__":
    raise SystemExit(main())
