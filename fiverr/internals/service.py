"""Supervise the existing Fiverr collection; preserve STOP and uncertain outcomes."""

import argparse
from datetime import datetime, timezone
import errno
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import time

from ...artifacts import read_json, run_lock, write_json
from .scope import validate_categories


def utc():
    return datetime.now(timezone.utc).isoformat()


def retry_delay(attempt):
    return min(300, 2 ** min(max(0, attempt - 1), 9))


def wait(directory, seconds):
    deadline = time.monotonic() + seconds
    while not (directory / "stop.requested").exists():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(min(0.2, remaining))
    return False


def owner_busy(directory):
    try:
        with run_lock(directory / ".owner"):
            return False
    except OSError as error:
        if lock_busy(error):
            return True
        raise


def lock_busy(error):
    return error.filename is None and (
        error.errno in (errno.EACCES, errno.EAGAIN) or getattr(error, "winerror", None) in (32, 33)
    )


def drain(child, directory, operation="service_interrupt"):
    stop_error = None
    while child.poll() is None:
        try:
            time.sleep(0.2)
        except KeyboardInterrupt:
            # Cooperative drain: never terminate an HTTP/paid owner.
            stop = directory / "stop.requested"
            if not stop.exists():
                try:
                    write_json(stop, {"operation": operation, "at": utc()})
                except OSError as error:
                    # Still wait for the actual owner if the disk cannot publish STOP.
                    stop_error = error
    if stop_error is not None:
        raise stop_error
    return child.returncode


def checkpoint(directory):
    path = directory / "checkpoint.json"
    if not path.exists():
        return None, {}
    data = path.read_bytes()
    return hashlib.sha256(data).hexdigest(), read_json(path)


def supervise(directory, command, *, settings=None):
    """Restart crashed workers, never reset tasks, guards, claims or a user's STOP.

    The collection lock, not a saved PID, decides whether another owner is alive.
    A worker's explicit blocked result is terminal for this supervisor invocation.
    """
    directory = Path(directory).resolve()
    from .catalogue import catalogue_database

    files = [directory / name for name in ("collection.json", "queue.sqlite")]
    for path in [*files, catalogue_database(directory)]:
        if not path.is_file():
            raise ValueError("existing_collection_required")
    manifest = read_json(directory / "collection.json")
    if manifest.get("version") != 1 or not manifest.get("id"):
        raise ValueError("invalid_collection_manifest")
    with run_lock(directory / ".service-owner"):
        state_path = directory / "service.json"
        previous = read_json(state_path) if state_path.exists() else {}
        failures = previous.get("restart_attempts", 0)
        if type(failures) is not int or failures < 0:
            raise ValueError("invalid_service_restart_state")

        def record(status, **values):
            write_json(
                state_path,
                {
                    "version": 1,
                    "pid": os.getpid(),
                    "collection_id": manifest["id"],
                    "updated_at": utc(),
                    "status": status,
                    "restart_attempts": failures,
                    **values,
                },
            )

        if previous.get("status") == "retry_wait":
            if not wait(directory, min(300, max(0, previous.get("retry_at", 0) - time.time()))):
                record("stopped")
                return 0
        while not (directory / "stop.requested").exists():
            if owner_busy(directory):
                record("waiting_owner")
                if not wait(directory, 5):
                    break
                continue
            before, _ = checkpoint(directory)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
            stdout = directory / f"worker-{stamp}.stdout.log"
            stderr = directory / f"worker-{stamp}.stderr.log"
            started = time.monotonic()
            with stdout.open("xb") as output, stderr.open("xb") as errors:
                try:
                    child = subprocess.Popen(
                        command,
                        cwd=Path(__file__).resolve().parents[3],
                        stdin=subprocess.DEVNULL,
                        stdout=output,
                        stderr=errors,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                except OSError as error:
                    # No exception text: callers can put sensitive data in paths/options.
                    record("launch_error", error=type(error).__name__)
                    code = None
                else:
                    try:
                        write_json(
                            directory / "worker.json",
                            {
                                **(settings or {}),
                                "pid": child.pid,
                                "supervisor_pid": os.getpid(),
                                "started_at": utc(),
                                "directory": str(directory),
                                "stdout": str(stdout),
                                "stderr": str(stderr),
                                "route_policy": "checker_fiverr_captcha_current_ip_only",
                            },
                        )
                        record("running", worker_pid=child.pid)
                    except BaseException:
                        # A child exists even if its receipt cannot be published.
                        # Close admission and drain it before releasing ownership.
                        stop = directory / "stop.requested"
                        if not stop.exists():
                            try:
                                write_json(
                                    stop, {"operation": "service_publication_error", "at": utc()}
                                )
                            except OSError:
                                pass
                        drain(child, directory)
                        raise
                    code = drain(child, directory)
            after, result = checkpoint(directory)
            if (directory / "stop.requested").exists():
                record("stopped", worker_exit_code=code)
                return 0
            if code == 2 or before != after and code == 0:
                status = result.get("status")
                reason = result.get("stop_reason")
                if status == "paused" and reason == "disk_space":
                    record("disk_wait", retry_at=time.time() + 60)
                    if not wait(directory, 60):
                        break
                    continue
                if status in ("blocked", "partial", "frontier_exhausted", "stopped", "paused"):
                    record(status, stop_reason=reason, worker_exit_code=code)
                    return 0
            if time.monotonic() - started >= 300:
                failures = 0
            failures += 1
            delay = retry_delay(failures)
            record("retry_wait", worker_exit_code=code, retry_at=time.time() + delay)
            if not wait(directory, delay):
                break
        record("stopped")
        return 0


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--directory", type=Path, required=True)
    cli.add_argument("--workers", type=int, default=8)
    cli.add_argument("--media-workers", type=int, default=4)
    cli.add_argument("--batch-requests", type=int, default=32)
    cli.add_argument("--pause", type=float, default=0.5)
    cli.add_argument("--solve-challenges", action="store_true")
    cli.add_argument("--category", action="append")
    cli.add_argument("--campaign", type=Path)
    args = cli.parse_args(argv)
    if (
        not 1 <= args.workers <= 64
        or not 1 <= args.media_workers <= 256
        or args.batch_requests < 1
        or not 0 <= args.pause < float("inf")
    ):
        cli.error("invalid collection limits")
    try:
        categories = validate_categories(args.category)
        if args.campaign is not None:
            from .campaign import validate_plan

            validate_plan(read_json(args.campaign))
            if categories is not None:
                raise ValueError("campaign_and_category_are_exclusive")
            args.campaign = str(args.campaign.resolve())
    except (OSError, ValueError) as error:
        cli.error(str(error))
    args.category = list(categories) if categories is not None else None
    command = [
        sys.executable,
        "-X",
        "utf8",
        "-B",
        str(Path(__file__).resolve().parents[2] / "run.py"),
        "--module",
        "fl_curiosity.fiverr.internals.catalogue",
        "--directory",
        str(args.directory.resolve()),
        "--workers",
        str(args.workers),
        "--media-workers",
        str(args.media_workers),
        "--batch-requests",
        str(args.batch_requests),
        "--pause",
        str(args.pause),
    ]
    if args.solve_challenges:
        command.append("--solve-challenges")
    for category in args.category or ():
        command.extend(("--category", category))
    if args.campaign is not None:
        command.extend(("--campaign", args.campaign))
    try:
        return supervise(
            args.directory, command, settings=vars(args) | {"directory": str(args.directory)}
        )
    except KeyboardInterrupt:
        stop = args.directory / "stop.requested"
        if not stop.exists():
            write_json(stop, {"operation": "service_interrupt", "at": utc()})
        return 0
    except OSError as error:
        if lock_busy(error):
            return 0
        raise


if __name__ == "__main__":
    raise SystemExit(main())
