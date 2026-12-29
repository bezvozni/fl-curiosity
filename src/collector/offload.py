"""What the collector does with downloaded files: the media mode, and moving files to cloud
storage, laid out like the site, so the local files folder is only a buffer (ADR-0018).

The owner switches the mode by hand, with one environment variable that the start script
(outside the repository) gives every collector:

    FL_CURIOSITY_MEDIA=off      no file is downloaded; media tasks wait in the queue
    FL_CURIOSITY_MEDIA=local    files stay in the files folder (the default)
    FL_CURIOSITY_MEDIA=cloud    as local, and every OFFLOAD_SECONDS the files older than
                                MIN_AGE_SECONDS move to FL_CURIOSITY_OFFLOAD/<site>

FL_CURIOSITY_OFFLOAD is an rclone destination such as ``gdrive:earnings/fl-curiosity/downloads``.
rclone reads its own configuration (RCLONE_CONFIG, a file outside the repository): this module
never sees a credential. FL_CURIOSITY_RCLONE names the program when it is not on PATH.

In the files folder a file is ``<sha256>.<ext>``. Moving it takes three steps, each safe to
repeat after a crash:

1. place: the site's ``places`` says which entity the file belongs to, and the file gets a
   readable path such as ``alice/gigs/logo-design-123/01-cover-0a1b2c3d.jpg``; the row
   ``file_place`` (location ``outbox``) is written first,
2. the file is renamed to ``<files>/outbox/<path>``,
3. ``rclone move`` uploads the outbox; each file gone from it becomes location ``cloud``.

rclone runs with fixed pacing (RCLONE_PACING) and a time limit: it starts no new upload after
RCLONE_MINUTES (``--max-duration``, exit code 10, the next batch continues) and is killed
RCLONE_KILL_MINUTES after that. Its NOTICE lines (errors and a stats line every minute) go to
the collector log, so a slow upload is visible while it runs (issue #22).

A file is placed once, by its content: the same file under several URLs is stored once, and
``file_location`` gives every URL its file. A file no entity names goes to ``_unlinked/``.
The ``files`` row stays, so a moved file is never downloaded again. Uploading the owner's own
files is not access to a collected site, so it does not go through the request gateway.
"""

from collections import deque
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import threading
import time
import unicodedata
from urllib.parse import unquote, urlsplit

from . import telemetry
from .storage import transaction
from .storage.clock import utc

log = logging.getLogger("fl_curiosity")

MODES = ("off", "local", "cloud")

OFFLOAD_SECONDS = 3600

# After a failed rclone run (a crash, a kill, Windows shutting it down) the next batch starts after
# OFFLOAD_RETRY_SECONDS, doubling after each failure in a row up to OFFLOAD_SECONDS (issue #26).
OFFLOAD_RETRY_SECONDS = 300

# The wait between batches goes in steps of WAKE_STEP_SECONDS; a step that took longer than
# WAKE_GAP_SECONDS more by the wall clock or the monotonic clock means the machine slept or
# hibernated, and a batch starts at once (issue #26).
WAKE_STEP_SECONDS = 60

WAKE_GAP_SECONDS = 120

MIN_AGE_SECONDS = 15 * 60  # a file this old is complete and its row is written

PARTIAL = ".part"  # pages.save_media writes <name>.part first, then renames it

OUTBOX = "outbox"  # <files>/outbox/<path>: placed files waiting for upload

UNLINKED = "_unlinked"

BATCH_FILES = 2000  # files placed and uploaded by one rclone run

MAX_PATH = 240  # characters of '<site>/<path>' in the cloud

SLUG_LIMIT = 50  # characters of a title in an entity folder name

NAME_LIMIT = 60  # characters of the original file name in a placed name

RCLONE_MINUTES = 50  # rclone starts no new upload after this (--max-duration, soft cutoff)

# Then it is killed if it still runs. The uploads in flight at the soft limit need this long on a
# slow link: at ~100 KB/s they did not finish in 10 minutes and were lost (issue #52).
RCLONE_KILL_MINUTES = 30

DURATION_EXCEEDED = 10  # rclone's exit code when --max-duration stopped it: not a failure

OUTCOMES = {0: "done", DURATION_EXCEEDED: "cut"}  # parser.offload.outcome; any other: failed

# Measured on the owner's PC (issue #22). With the client_id rclone shares with all its users
# Google refused many requests (403 rateLimitExceeded): 20 files took 5 m 54 s with 4 transfers
# and 13 m 57 s with 16. With an own client_id there are no refusals; one file costs about 7.6 API
# calls of about 1 s each on this link (lookups and creation of its 3 folder levels, the upload,
# and a PATCH per folder for its modification time, skipped with --no-update-dir-modtime), and the
# upload link carries about 1 MB/s in all. 8 transfers per site hide the latency of the calls;
# more only share the same link.
RCLONE_PACING = (
    "--transfers",
    "8",
    "--checkers",
    "8",
    "--tpslimit",
    "10",
    "--no-update-dir-modtime",
)

# Errors and a one-line stats line every minute, both at NOTICE, to the collector log.
RCLONE_LOG = (
    "--log-level",
    "NOTICE",
    "--stats",
    "1m",
    "--stats-one-line",
    "--stats-log-level",
    "NOTICE",
)

# Names Windows refuses for a file or folder, whatever the extension.
RESERVED = {"con", "prn", "aux", "nul"} | {f"{p}{n}" for p in ("com", "lpt") for n in range(10)}


@dataclass(frozen=True)
class Settings:
    mode: str = "local"
    remote: str | None = None  # <FL_CURIOSITY_OFFLOAD>/<site> in cloud mode
    rclone: str = "rclone"


@dataclass(frozen=True)
class Place:
    """Where a site puts the file of url: folders under the site's folder, the file's position
    in its entity (NN), and a name for it (None: the last part of the URL)."""

    url: str
    folders: tuple
    position: int | None = None
    name: str | None = None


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


def segment(text, limit=SLUG_LIMIT):
    """text as one safe path part: lower case letters and digits of any script joined by '-',
    at most limit characters; '' when nothing is left."""
    text = unicodedata.normalize("NFKC", str(text or "")).lower()
    text = re.sub(r"[\W_]+", "-", text).strip("-")
    text = text[:limit].rstrip("-")
    if text in RESERVED:
        text += "-"
    return text


def entity(title, key):
    """An entity's folder: '<title>-<id>', or '<id>' without a title."""
    slug = segment(title)
    key = segment(key, 40) or "x"
    return f"{slug}-{key}" if slug else key


def url_name(url):
    """The last part of a URL's path without its extension."""
    last = unquote(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    return last.rsplit(".", 1)[0] if "." in last else last


def placed_path(place, sha256, extension, limit):
    """The path of the file sha256 for place, at most limit characters; _unlinked otherwise."""
    folders = [segment(folder, 60) or "_" for folder in place.folders]
    name = segment(place.name.rsplit(".", 1)[0] if place.name else url_name(place.url), NAME_LIMIT)
    head = f"{place.position:02d}-" if place.position is not None else ""
    tail = f"-{sha256[:8]}{extension}" if name else f"{sha256[:8]}{extension}"
    base = "/".join(folders) + "/"
    room = limit - len(base) - len(head) - len(tail)
    if room < 0:
        return unlinked(sha256, extension)
    name = name[:room].rstrip("-")
    if not name:
        tail = f"{sha256[:8]}{extension}"
    return base + head + name + tail


def unlinked(sha256, extension):
    return f"{UNLINKED}/{sha256}{extension}"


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


def waiting(outbox):
    """{path relative to outbox: bytes} of the files waiting for upload."""
    outbox = Path(outbox)
    if not outbox.is_dir():
        return {}
    found = {
        path.relative_to(outbox).as_posix(): path.stat().st_size
        for path in outbox.rglob("*")
        if path.is_file() and not path.name.endswith(PARTIAL)
    }
    return dict(sorted(found.items()))


def place(db, found, places, limit):
    """{local name: path} for the files of found ({name: bytes}); writes file_place rows of
    files placed for the first time (location outbox). A file placed before keeps its path."""
    shas = {name: name.split(".", 1)[0] for name in found}
    known = {}
    for sha256, path in db.execute(
        "SELECT sha256, path FROM file_place WHERE sha256 IN (SELECT value FROM json_each(?))",
        (_json(shas.values()),),
    ):
        known[sha256] = path
    new = [name for name in found if shas[name] not in known]
    where = _where(db, [shas[name] for name in new], places)
    taken = set()
    rows = []
    at = utc().isoformat()
    plan = {}
    for name in found:
        sha256 = shas[name]
        if sha256 in known:
            plan[name] = known[sha256]
            continue
        extension = PurePosixPath(name).suffix
        target = where.get(sha256)
        path = placed_path(target, sha256, extension, limit) if target else None
        if path is None or path in taken or _used(db, path):
            path = unlinked(sha256, extension)
        taken.add(path)
        plan[name] = path
        rows.append((sha256, "outbox", path, None, found[name], at))
        known[sha256] = path  # the same content under another extension goes to this path
    db.executemany(
        "INSERT INTO file_place(sha256,location,path,remote,bytes,placed_at) VALUES(?,?,?,?,?,?)",
        rows,
    )
    return plan


def _json(values):
    return json.dumps(list(values))


def _used(db, path):
    return db.execute("SELECT 1 FROM file_place WHERE path=?", (path,)).fetchone() is not None


def _where(db, shas, places):
    """{sha256: Place}: the first place the site gives for any URL of each file."""
    if not shas or places is None:
        return {}
    urls = {}
    for url, sha256 in db.execute(
        "SELECT url, sha256 FROM files WHERE sha256 IN (SELECT value FROM json_each(?))",
        (_json(shas),),
    ):
        urls[url] = sha256
    db.execute("CREATE TEMP TABLE IF NOT EXISTS placing(url TEXT PRIMARY KEY)")
    db.execute("DELETE FROM placing")
    db.executemany("INSERT INTO placing(url) VALUES(?)", [(url,) for url in urls])
    where: dict = {}
    for row in places(db):
        sha256 = urls.get(row.url)
        if sha256 is not None and sha256 not in where:
            where[sha256] = row
    db.execute("DELETE FROM placing")
    return where


class OffloadError(RuntimeError):
    pass


def offload(
    database,
    folder,
    remote,
    *,
    places=None,
    rclone="rclone",
    now,
    min_age=MIN_AGE_SECONDS,
    batch=BATCH_FILES,
    minutes=RCLONE_MINUTES,
    site=None,
    run=None,
):
    """Place up to batch old files of folder and upload the outbox to remote with rclone.
    Returns {"placed", "moved", "bytes", "more"}; more: old files are still left in folder.
    OffloadError when rclone failed (what it moved is noted); rclone stopped by its time limit is
    not a failure, the rest goes in the next batch (more)."""
    run = run or run_rclone
    site = site or remote.rstrip("/").rsplit("/", 1)[-1]
    folder = Path(folder)
    outbox = folder / OUTBOX
    found = candidates(folder, now, min_age)
    more = len(found) > batch
    found = dict(list(found.items())[:batch])
    limit = MAX_PATH - len(remote.rstrip("/").rsplit("/", 1)[-1]) - 1
    stuck = []
    with transaction(database) as db:
        uploaded(db, folder, outbox, remote)
        plan = place(db, found, places, limit) if found else {}
    for name, path in plan.items():
        target = outbox / path
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(folder / name, target)
        except OSError as error:  # one file that cannot move does not hold back the rest
            stuck.append(f"{name}: {error}")
    pending = waiting(outbox)
    result = {"placed": len(found) - len(stuck), "moved": 0, "bytes": 0, "more": more}
    telemetry.outbox(site, len(pending))
    if not pending:
        if stuck:
            raise OffloadError(f"{len(stuck)} files not renamed, e.g. {stuck[0]}")
        return result
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as listing:
        listing.write("\n".join(pending) + "\n")
    log.info(
        "%s offload: %d files placed, uploading %d (%d bytes) to %s",
        site,
        result["placed"],
        len(pending),
        sum(pending.values()),
        remote,
    )
    started = time.monotonic()
    try:
        command = [rclone, "move", str(outbox), remote, "--files-from", listing.name]
        command += ["--no-traverse", "--delete-empty-src-dirs", *RCLONE_LOG, *RCLONE_PACING]
        command += ["--max-duration", f"{minutes}m", "--cutoff-mode", "soft"]
        done = run(
            command,
            timeout=(minutes + RCLONE_KILL_MINUTES) * 60,
            echo=lambda line: log.info("%s rclone: %s", site, line),
        )
    finally:
        os.unlink(listing.name)
    moved = {path: size for path, size in pending.items() if not (outbox / path).exists()}
    if moved:
        at = utc().isoformat()
        with transaction(database) as db:
            db.executemany(
                "UPDATE file_place SET location='cloud', remote=?, placed_at=? WHERE path=?",
                [(remote, at, path) for path in moved],
            )
    result.update(moved=len(moved), bytes=sum(moved.values()))
    left = len(pending) - len(moved)
    seconds = time.monotonic() - started
    outcome = OUTCOMES.get(done.returncode, "failed")
    telemetry.offloaded(site, len(moved), result["bytes"], left, seconds, outcome)
    log.info(
        "%s offload: %d files (%d bytes) moved in %.0f s, %d left in the outbox, rclone %s",
        site,
        len(moved),
        result["bytes"],
        seconds,
        left,
        outcome,
    )
    if done.returncode == DURATION_EXCEEDED:
        result["more"] = True  # the time limit stopped it: the next batch goes on at once
    elif done.returncode:
        tail = (done.stderr or done.stdout or "").strip()[-500:]
        raise OffloadError(f"rclone exited {done.returncode} after {result['moved']} files: {tail}")
    if stuck:
        raise OffloadError(f"{len(stuck)} files not renamed, e.g. {stuck[0]}")
    return result


def retry_after(failures):
    """Seconds to wait after failures failed batches in a row (at least 1)."""
    return min(OFFLOAD_RETRY_SECONDS * 2 ** (failures - 1), OFFLOAD_SECONDS)


def rest(
    stopping,
    seconds,
    *,
    step=WAKE_STEP_SECONDS,
    gap=WAKE_GAP_SECONDS,
    wall=time.time,
    monotonic=time.monotonic,
):
    """Wait up to seconds, in steps of step, until stopping is set. Returns the seconds the
    machine slept when a step lasted more than gap longer than planned by either clock (the
    wait ends then, so the next batch starts at once); 0 after a full wait or a stop."""
    left = seconds
    while left > 0:
        planned = min(step, left)
        started = (wall(), monotonic())
        if stopping.wait(planned):
            return 0
        spent = max(wall() - started[0], monotonic() - started[1])
        if spent > planned + gap:
            return spent - planned
        left -= planned
    return 0


def run_rclone(command, *, timeout, echo):
    """Run rclone; every line it writes goes to echo as it comes. Killed after timeout seconds
    (returncode -9 then). The completed process keeps the last lines as stderr."""
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    killed = threading.Event()

    def kill():
        killed.set()
        process.kill()

    timer = threading.Timer(timeout, kill)
    timer.daemon = True
    timer.start()
    last: deque = deque(maxlen=20)
    try:
        assert process.stdout is not None
        for line in process.stdout:
            line = line.rstrip()
            if line:
                last.append(line)
                echo(line)
        returncode = process.wait()
    finally:
        timer.cancel()
    if killed.is_set():
        last.append(f"killed after {timeout} s")
        returncode = -9
    return subprocess.CompletedProcess(command, returncode, "", "\n".join(last))


def uploaded(db, folder, outbox, remote):
    """Mark cloud the outbox rows whose file left the outbox without being noted (the collector
    was stopped while rclone ran: rclone move removes a file only after it is uploaded). A row
    whose file is still in folder (written, not yet renamed) stays outbox."""
    gone = []
    for sha256, path in db.execute("SELECT sha256, path FROM file_place WHERE location='outbox'"):
        if (outbox / path).exists() or any(folder.glob(sha256 + ".*")):
            continue
        gone.append(path)
    if gone:
        at = utc().isoformat()
        db.executemany(
            "UPDATE file_place SET location='cloud', remote=?, placed_at=? WHERE path=?",
            [(remote, at, path) for path in gone],
        )
