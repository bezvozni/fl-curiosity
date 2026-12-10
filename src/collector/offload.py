"""What the collector does with downloaded files: the media mode, and moving files to cloud
storage so the local files folder is only a buffer (ADR-0018).

The owner switches the mode by hand, with one environment variable that the start script
(outside the repository) gives every collector:

    FL_CURIOSITY_MEDIA=off      no file is downloaded; media tasks wait in the queue
    FL_CURIOSITY_MEDIA=local    files stay in the files folder (the default)
    FL_CURIOSITY_MEDIA=cloud    as local, and every OFFLOAD_SECONDS the files older than
                                MIN_AGE_SECONDS move to FL_CURIOSITY_OFFLOAD/<site>

FL_CURIOSITY_OFFLOAD is an rclone destination such as ``gdrive:earnings/fl-curiosity/downloads``.
rclone reads its own configuration (RCLONE_CONFIG, a file outside the repository): this module
never sees a credential. FL_CURIOSITY_RCLONE names the program when it is not on PATH.

A moved file keeps its ``files`` row (URL, hash, name, size): the queue, not the file on disk,
decides that a URL is never downloaded again. The ``offloaded`` table notes where it went.
Uploading the owner's own files is not access to a collected site, so it does not go through
the request gateway.
"""

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import tempfile

from .storage import transaction
from .storage.clock import utc

MODES = ("off", "local", "cloud")

OFFLOAD_SECONDS = 3600

MIN_AGE_SECONDS = 15 * 60  # a file this old is complete and its row is written

PARTIAL = ".part"  # pages.save_media writes <name>.part first, then renames it


@dataclass(frozen=True)
class Settings:
    mode: str = "local"
    remote: str | None = None  # <FL_CURIOSITY_OFFLOAD>/<site> in cloud mode
    rclone: str = "rclone"


def settings(site, environ=os.environ):
    """The media mode of one site's collector; ValueError for a mode that cannot work."""
    mode = (environ.get("FL_CURIOSITY_MEDIA") or "local").strip().lower()
    if mode not in MODES:
        raise ValueError(f"FL_CURIOSITY_MEDIA must be one of {', '.join(MODES)}, not {mode!r}")
    rclone = (environ.get("FL_CURIOSITY_RCLONE") or "rclone").strip()
    if mode != "cloud":
        return Settings(mode, None, rclone)
    base = (environ.get("FL_CURIOSITY_OFFLOAD") or "").strip().rstrip("/")
    if not base:
        raise ValueError("FL_CURIOSITY_MEDIA=cloud needs FL_CURIOSITY_OFFLOAD (an rclone path)")
    return Settings(mode, f"{base}/{site}", rclone)


def candidates(folder, now, min_age=MIN_AGE_SECONDS):
    """{name: bytes} of the complete files in folder that are at least min_age seconds old."""
    found: dict[str, int] = {}
    folder = Path(folder)
    if not folder.is_dir():
        return found
    for path in folder.iterdir():
        if not path.is_file() or path.name.endswith(PARTIAL):
            continue
        stat = path.stat()
        if now - stat.st_mtime >= min_age:
            found[path.name] = stat.st_size
    return dict(sorted(found.items()))


class OffloadError(RuntimeError):
    pass


def offload(
    database, folder, remote, *, rclone="rclone", now, min_age=MIN_AGE_SECONDS, run=subprocess.run
):
    """Move the old files of folder to remote with rclone; note each moved file. Returns
    {"moved": files, "bytes": size}; OffloadError when rclone failed (moved files are noted)."""
    folder = Path(folder)
    found = candidates(folder, now, min_age)
    if not found:
        return {"moved": 0, "bytes": 0}
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as listing:
        listing.write("\n".join(found) + "\n")
    try:
        command = [rclone, "move", str(folder), remote, "--files-from", listing.name]
        command += ["--no-traverse", "--log-level", "ERROR"]
        done = run(command, capture_output=True, text=True)
    finally:
        os.unlink(listing.name)
    moved = {name: size for name, size in found.items() if not (folder / name).exists()}
    if moved:
        at = utc().isoformat()
        with transaction(database) as db:
            db.executemany(
                "INSERT OR REPLACE INTO offloaded(path,remote,bytes,offloaded_at) VALUES(?,?,?,?)",
                [(name, remote, size, at) for name, size in moved.items()],
            )
    result = {"moved": len(moved), "bytes": sum(moved.values())}
    if done.returncode:
        tail = (done.stderr or done.stdout or "").strip()[-500:]
        raise OffloadError(f"rclone exited {done.returncode} after {result['moved']} files: {tail}")
    return result
