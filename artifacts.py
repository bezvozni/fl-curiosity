"""Shared JSON artifact IO and process locks; no network or database access."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import time
import uuid


def read_json(path):
    return (
        json.loads(sys.stdin.read())
        if str(path) == "-"
        else json.loads(Path(path).read_text(encoding="utf-8-sig"))
    )


def absolute_path(path):
    # Windows realpath can expose its extended prefix while another thread creates
    # a parent directory. Keep the public filename stable across that race.
    value = str(Path(path).resolve())
    if os.name == "nt" and value.startswith("\\\\?\\UNC\\"):
        value = "\\\\" + value[8:]
    elif os.name == "nt" and value.startswith("\\\\?\\"):
        value = value[4:]
    return Path(value)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep the temporary basename short: appending a UUID to an identified gig
    # filename can exceed Windows MAX_PATH even when the final path fits.
    # Directory readers must never mistake an unpublished file for a JSON result.
    temp = path.with_name(".tmp-" + uuid.uuid4().hex)
    try:
        with temp.open("x", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        # A short-lived Windows reader can deny DELETE sharing on the old file.
        # Retry publication of the same complete temporary file, never the work
        # that produced it. Persistent and unrelated errors still reach callers.
        # A monitor or a person reading a large result.json can hold it for seconds,
        # so the retries span about ten seconds before the error stops the caller.
        delays = (0.01, 0.02, 0.04, 0.08, 0.16, 0.32, 0.64, 1.0, 1.0, 2.0, 2.0, 3.0)
        for attempt in range(len(delays) + 1):
            try:
                temp.replace(path)
                break
            except OSError as error:
                if getattr(error, "winerror", None) not in (5, 32, 33) or attempt == len(delays):
                    raise
                time.sleep(delays[attempt])
    finally:
        if temp.exists():
            temp.unlink()


@contextmanager
def run_lock(directory, wait_seconds=0):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    handle = (directory / ".lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            end = time.monotonic() + wait_seconds
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= end:
                        raise
                    time.sleep(0.025)
            # Byte zero can be locked beyond EOF; initialize only while owning it.
            if handle.seek(0, 2) == 0:
                handle.write(b"0")
                handle.flush()
        else:
            import fcntl

            end = time.monotonic() + wait_seconds
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        raise
                    time.sleep(0.025)
        yield
    finally:
        handle.close()
