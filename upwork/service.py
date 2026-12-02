"""Restart the existing Upwork watch after crashes; preserve STOP and fatal outcomes."""

from hashlib import sha256
import errno
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request

from ..artifacts import absolute_path, run_lock, write_json
from .watch import arguments

ROOT = Path(__file__).resolve().parents[2]
GATEWAY_HEALTH = (
    os.environ.get("REQUEST_GATEWAY_URL", "http://127.0.0.1:18890").rstrip("/") + "/v1/health"
)
HUB_MAINTENANCE = (
    os.environ.get("VPN_HUB_URL", "http://127.0.0.1:18889").rstrip("/") + "/v1/maintenance"
)


def hub_ready():
    """A local readiness read issues no lease or target/solver request."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(GATEWAY_HEALTH, timeout=3) as response:
            raw = response.read(65537)
            if response.status != 200 or len(raw) > 65536:
                return False
            gw = json.loads(raw)
            if not isinstance(gw, dict) or gw.get("ok") is not True or gw.get("draining") is True:
                return False
        with opener.open(HUB_MAINTENANCE, timeout=3) as response:
            raw = response.read(65537)
            if response.status != 200 or len(raw) > 65536:
                return False
            value = json.loads(raw)
            return isinstance(value, dict) and value.get("state") == "running"
    except (OSError, ValueError, urllib.error.URLError, http.client.HTTPException):
        return False


def command(args):
    """Keep the native watch and all validated collection options as the sole child."""
    result = [
        sys.executable,
        "-X",
        "utf8",
        "-B",
        str(ROOT / "fl-parsing/run.py"),
        "--module",
        "fl_parsing.monitored",
        "fl_parsing.upwork.watch",
        "--db",
        str(absolute_path(args.db)),
        "--state",
        str(absolute_path(args.state)),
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
                if code == 2 or outcome == "blocked":
                    publish(status="blocked", next_retry_at=None)
                    return 0
                if code == 0 or outcome in ("complete", "stopped"):
                    publish(status=outcome or "complete", next_retry_at=None)
                    return 0
                if monotonic() - started_monotonic >= 300:
                    delay = 30
                publish(status="retrying", next_retry_at=clock() + delay)
                if not pause(delay):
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
