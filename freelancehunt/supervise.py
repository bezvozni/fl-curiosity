"""Run one durable FH worker, respecting STOP and existing process locks."""

import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import time

from ..artifacts import run_lock, write_json
from ..paths import FREELANCEHUNT_V2_DB, FREELANCEHUNT_V2_WATCH
from .watch import ROOT


def worker_command(folder, database, workers, solve_challenges, provider):
    command = [
        sys.executable,
        "-X",
        "utf8",
        "-B",
        str(Path(__file__).resolve().parents[1] / "run.py"),
        "--module",
        "fl_curiosity.freelancehunt.watch",
        "--folder",
        str(folder),
        "--db",
        str(database),
        "--workers",
        str(workers),
        "--provider",
        provider,
    ]
    if solve_challenges:
        command.append("--solve-challenges")
    return command


def queue_available(folder):
    try:
        with run_lock(folder):
            return True
    except OSError:
        # A manual worker may still own this queue. PID receipts are not locks.
        return False


def source_commit():
    root = Path(__file__).resolve().parents[1]
    git = Path("D:/coding-agents/tools/git/cmd/git.exe")
    try:
        paths = ["freelancehunt"]
        paths.extend(str(path.relative_to(root)) for path in root.glob("*.py"))
        changed = subprocess.run(
            [str(git), "status", "--porcelain", "--untracked-files=all", "--", *paths],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout.splitlines()
        if any(line.endswith(".py") for line in changed):
            return None
        return subprocess.run(
            [str(git), "rev-parse", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


@contextmanager
def supervisor_lock(folder):
    with run_lock(folder / "supervisor"):
        yield


def supervise(
    *,
    folder=FREELANCEHUNT_V2_WATCH,
    database=FREELANCEHUNT_V2_DB,
    workers=8,
    solve_challenges=False,
    provider="auto",
    popen=None,
    sleep=time.sleep,
    available=queue_available,
    stop_requested=None,
):
    if type(workers) is not int or not 1 <= workers <= 256:
        raise ValueError("invalid_worker_count")
    folder, database = Path(folder).resolve(), Path(database).resolve()
    popen = subprocess.Popen if popen is None else popen
    state = {
        "pid": os.getpid(),
        "started_at": time.time(),
        "running": True,
        "phase": "starting",
        "worker_pid": None,
        "restarts": 0,
        "last_exit": None,
        "next_retry_at": None,
    }

    def stopped():
        return (folder / "STOP").exists() or (stop_requested is not None and stop_requested())

    def publish():
        write_json(folder / "supervisor.json", {**state, "updated_at": time.time()})

    def wait(seconds):
        end = time.monotonic() + seconds
        while not stopped() and time.monotonic() < end:
            sleep(min(0.5, max(0, end - time.monotonic())))

    with supervisor_lock(folder):
        delay = 5
        while not stopped():
            if not available(folder):
                state.update(phase="waiting_existing_worker", worker_pid=None)
                publish()
                wait(5)
                continue
            if stopped():
                break
            state.update(phase="starting", next_retry_at=None)
            publish()
            command = worker_command(folder, database, workers, solve_challenges, provider)
            stamp = str(time.time_ns())
            stdout, stderr = folder / f"stdout-{stamp}.log", folder / f"stderr-{stamp}.log"
            env = dict(os.environ)
            env.pop("FH_SOURCE_COMMIT", None)
            commit = source_commit()
            if commit:
                env["FH_SOURCE_COMMIT"] = commit
            if stopped():
                break
            process = None
            try:
                with stdout.open("ab") as out, stderr.open("ab") as err:
                    process = popen(
                        command,
                        cwd=str(Path(__file__).resolve().parents[2]),
                        env=env,
                        stdout=out,
                        stderr=err,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    )
                state.update(phase="running", worker_pid=process.pid)
                try:
                    write_json(
                        folder / "launch.json",
                        {
                            "pid": process.pid,
                            "supervisor_pid": os.getpid(),
                            "started_at": time.time(),
                            "source_commit": commit,
                            "workers": workers,
                            "solve_challenges": solve_challenges,
                            "stdout": str(stdout),
                            "stderr": str(stderr),
                        },
                    )
                except OSError:
                    pass  # Keep the actual child handle even if a receipt cannot be written.
                began = time.monotonic()
                published, phase = float("-inf"), None
                while process.poll() is None:
                    state["phase"] = "stopping" if stopped() else "running"
                    if time.monotonic() - published >= 5 or phase != state["phase"]:
                        try:
                            publish()
                        except OSError:
                            pass  # Publication failure never starts a second worker.
                        published, phase = time.monotonic(), state["phase"]
                    sleep(0.5)
                state["last_exit"] = process.returncode
                if time.monotonic() - began >= 300:
                    delay = 5
            except OSError:
                if process is not None:
                    raise  # Never lose ownership of a child through a spawn retry.
                state["last_exit"] = "spawn_failed"
            if stopped():
                break
            state.update(worker_pid=None, phase="backoff", next_retry_at=time.time() + delay)
            state["restarts"] += 1
            publish()
            wait(delay)
            delay = min(300, delay * 2)
        state.update(running=False, phase="stopped", worker_pid=None, next_retry_at=None)
        publish()
    return state


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--folder", type=Path, default=FREELANCEHUNT_V2_WATCH)
    parser.add_argument("--db", type=Path, default=FREELANCEHUNT_V2_DB)
    parser.add_argument("--provider", default="auto")
    parser.add_argument("--solve-challenges", action="store_true")
    args = parser.parse_args(argv)
    try:
        supervise(
            folder=args.folder,
            database=args.db,
            workers=args.workers,
            provider=args.provider,
            solve_challenges=args.solve_challenges,
            # Set only by deploy.py; the user's STOP is checked separately.
            stop_requested=(args.folder / "DRAIN").exists,
        )
    except OSError:
        # Another supervisor may already own its OS lock. No process is killed.
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
