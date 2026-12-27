"""Queue, save and file the pages of a site in its result database, in one transaction each."""

import hashlib
from pathlib import Path
import time

from . import telemetry
from .storage import save_file, transaction, utc, walk
from .storage.queue import (
    queue_add,
    queue_done,
    queue_due,
    queue_rename,
    queue_rest,
    queue_revive,
    queue_wake,
)
from .site import MEDIA, NEVER

EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "audio/mpeg": ".mp3",
    "application/pdf": ".pdf",
}


def add(site, db, urls, now, *, wake=False, kind=None):
    """Queue pages (kind="media": files); wake makes queued ones ready now. Returns new ones."""
    added = 0
    for url in urls:
        if kind is None:
            url, name = site.key(url)
        else:
            name = kind
        if name is None:
            continue
        if wake:
            queue_wake(db, url, name, now)
        else:
            added += queue_add(db, url, name, now)
    return added


def revive(site, db, urls, now):
    """Queue pages, and start given-up and gone ones again; returns the new ones."""
    for url in urls:
        address, _ = site.key(url)
        if address is not None:
            queue_revive(db, address, now)
    return add(site, db, urls, now)


def start(site, database):
    """Prepare the database and seed it; a seed given up before is ready again (issue #148)."""
    site.prepare(database)
    now = time.time()
    with transaction(database) as db:
        add(site, db, site.seeds, now)
        for url in site.seed_urls():
            queue_revive(db, url, now)
        if site.walk is not None:
            # The listing grew while the collector was off: its first page does not wait for a
            # time set before (issue #46).
            add(site, db, site.seed_urls(), now, wake=True)
        for (url,) in db.execute("SELECT next_url FROM walk WHERE next_url IS NOT NULL").fetchall():
            # The page a walk waits for, queued under the kind it had before.
            queue_rename(db, url, site.key(url)[1])


def save(site, database, task, body, now):
    """Parse a fetched page and save it with the pages it leads to; returns save counts."""
    kind = site.kinds.BY_KIND[task["kind"]]
    with telemetry.step("parse page"):
        data = kind.parse(body, task["url"])
    observed_at = utc(now).isoformat()
    with telemetry.step("save records"), transaction(database) as db:
        saved = dict(kind.save(db, data, observed_at))
        created = saved.pop("created", [])
        following = site.follow(kind, data, created)
        saved["queued"] = add(site, db, following.add, now)
        add(site, db, following.wake, now, wake=True)
        saved["queued"] += revive(site, db, following.revive, now)
        page = site.walk(kind.kind, data, created) if site.walk is not None else None
        below = walk.step(db, page, task["url"], now) if page is not None else None
        refresh = site.refresh(kind.kind, data)
        if below == task["url"]:
            refresh = walk.REREAD_PAUSE
        elif below is not None:
            revive(site, db, [below], now)
            add(site, db, [below], now, wake=True)
        for prefix, seconds in following.rest.items():
            queue_rest(db, prefix, now + seconds)
        for prefix, seconds in following.due.items():
            queue_due(db, prefix, now + seconds)
        saved["media_queued"] = add(site, db, site.media_wanted(kind.kind, data), now, kind=MEDIA)
        saved["complete"] = bool(kind.complete(data))
        queue_done(db, task["url"], now + refresh, observed_at)
    return saved


def save_media(database, files, task, data, content_type, now):
    """Write a downloaded file into files/<sha256>.<ext> (once) and note it by URL."""
    digest = hashlib.sha256(data).hexdigest()
    folder = Path(files)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (digest + EXTENSIONS.get(content_type, ".bin"))
    if not path.exists():
        temporary = path.with_name(path.name + ".part")
        temporary.write_bytes(data)
        temporary.replace(path)
    observed_at = utc(now).isoformat()
    with transaction(database) as db:
        save_file(db, task["url"], digest, path.name, len(data), content_type, observed_at)
        queue_done(db, task["url"], now + NEVER, observed_at)
    return len(data)
