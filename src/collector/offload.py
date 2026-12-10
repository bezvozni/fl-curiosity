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

A file is placed once, by its content: the same file under several URLs is stored once, and
``file_location`` gives every URL its file. A file no entity names goes to ``_unlinked/``.
The ``files`` row stays, so a moved file is never downloaded again. Uploading the owner's own
files is not access to a collected site, so it does not go through the request gateway.
"""

from dataclasses import dataclass
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import unicodedata
from urllib.parse import unquote, urlsplit

from .storage import transaction
from .storage.clock import utc

MODES = ("off", "local", "cloud")

OFFLOAD_SECONDS = 3600

MIN_AGE_SECONDS = 15 * 60  # a file this old is complete and its row is written

PARTIAL = ".part"  # pages.save_media writes <name>.part first, then renames it

OUTBOX = "outbox"  # <files>/outbox/<path>: placed files waiting for upload

UNLINKED = "_unlinked"

BATCH_FILES = 2000  # files placed and uploaded by one rclone run

MAX_PATH = 240  # characters of '<site>/<path>' in the cloud

SLUG_LIMIT = 50  # characters of a title in an entity folder name

NAME_LIMIT = 60  # characters of the original file name in a placed name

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
    run=subprocess.run,
):
    """Place up to batch old files of folder and upload the outbox to remote with rclone.
    Returns {"placed", "moved", "bytes", "more"}; more: old files are still left in folder.
    OffloadError when rclone failed (what it moved is noted)."""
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
    if not pending:
        if stuck:
            raise OffloadError(f"{len(stuck)} files not renamed, e.g. {stuck[0]}")
        return result
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as listing:
        listing.write("\n".join(pending) + "\n")
    try:
        command = [rclone, "move", str(outbox), remote, "--files-from", listing.name]
        command += ["--no-traverse", "--delete-empty-src-dirs", "--log-level", "ERROR"]
        done = run(command, capture_output=True, text=True)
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
    if done.returncode:
        tail = (done.stderr or done.stdout or "").strip()[-500:]
        raise OffloadError(f"rclone exited {done.returncode} after {result['moved']} files: {tail}")
    if stuck:
        raise OffloadError(f"{len(stuck)} files not renamed, e.g. {stuck[0]}")
    return result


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
