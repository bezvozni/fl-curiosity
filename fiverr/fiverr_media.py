"""Download observed Fiverr gallery URLs directly; keep immutable file events."""

from .fiverr_providers import MAX_WORKERS, bounded_map
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import uuid
from urllib.parse import urlsplit

from ..network import get as hub_get
from ..transport import HTTPFailure, HubMaintenance
from ..paths import FIVERR_DATA
from . import fiverr_observations as store
from .fiverr_search import write_json
from .fiverr_contracts import absolute_path, read_json, VERSION, cli_error, file_cli_error

BASE = Path(__file__).parent
ALLOWED_HOSTS = {"fiverr-res.cloudinary.com"}
SAFE_MEDIA_ERRORS = frozenset(
    {
        "unresolved_placeholder",
        "unsupported_cdn_host",
        "byte_budget_exhausted",
        "not_media_content_type",
        "html_instead_of_media",
        "empty_media",
        "incomplete_body",
        "existing_file_hash_mismatch",
        "range_mismatch",
    }
)
# Exact transport messages that only mean "this attempt ran out of time".
TIME_LIMIT_ERRORS = frozenset(
    {"Request exceeded total time limit", "Response exceeded total time limit"}
)
# One ranged GET must fit the transport's per-request deadline on slow routes.
RANGE_CHUNK_BYTES = 8 * 1024 * 1024
MIN_RANGE_CHUNK_BYTES = 1024 * 1024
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


def _media_type(response):
    content_type = response.headers.get("Content-Type", "").split(";")[0].lower()
    if not content_type.startswith(("image/", "video/", "audio/")) and content_type not in (
        "application/pdf",
        "application/octet-stream",
    ):
        raise ValueError("not_media_content_type")
    return content_type


def _content_range(value):
    """Parse 'bytes start-end/total'; anything else is not a usable range."""
    if not isinstance(value, str) or not value.startswith("bytes "):
        raise ValueError("range_mismatch")
    span, _, total = value[6:].partition("/")
    start, _, end = span.partition("-")
    if not (start.isdigit() and end.isdigit() and total.isdigit()):
        raise ValueError("range_mismatch")
    start, end, total = int(start), int(end), int(total)
    if not 0 <= start <= end < total:
        raise ValueError("range_mismatch")
    return start, end, total


class _Stopped(Exception):
    """STOP arrived between two chunks of one file."""


class ResumableFile:
    """Partial bytes of one exact URL that survive failed attempts and restarts.

    The partial file and its JSON state are private to the files directory and
    are never published as a media file. Only a complete, size-checked body
    whose SHA-256 is computed from the stored bytes becomes a file artifact.
    """

    def __init__(self, output, url):
        key = hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]
        self.url = url
        self.part = output / (".resume-" + key + ".part")
        self.state_path = output / (".resume-" + key + ".json")

    def load(self):
        """Return (offset, state) for a consistent partial, else start over."""
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            size = self.part.stat().st_size
        except (OSError, ValueError):
            self.discard()
            return 0, {}
        if (
            not isinstance(state, dict)
            or state.get("url") != self.url
            or state.get("received") != size
            or type(state.get("total")) is not int
            or not 0 < size < state["total"]
        ):
            self.discard()
            return 0, {}
        return size, state

    def save(self, state):
        temporary = self.state_path.with_name(self.state_path.name + ".tmp")
        temporary.write_text(json.dumps(state), encoding="utf-8")
        temporary.replace(self.state_path)

    def discard(self):
        for path in (self.part, self.state_path):
            try:
                path.unlink()
            except FileNotFoundError:
                pass


MEDIA_TABLES = {
    "gig": ("media", "media_links", "download_events", "observations"),
    "portfolio": (
        "portfolio_media",
        "portfolio_media_links",
        "portfolio_download_events",
        "observations",
    ),
}


def _tables(namespace):
    """Resolve SQL identifiers only from the supported media namespaces."""
    if type(namespace) is not str or namespace not in MEDIA_TABLES:
        raise ValueError("invalid_media_namespace")
    return MEDIA_TABLES[namespace]


def quarantined_urls(db):
    """A durable unknown applies to every alias of the same URL in this collection."""
    tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    urls = set()
    for _, links, events, _ in MEDIA_TABLES.values():
        if events in tables:
            urls.update(
                url
                for (url,) in db.execute(
                    f"SELECT DISTINCT l.url FROM {events} d JOIN {links} l "
                    "ON l.row_id=d.media_link_id WHERE d.error='hub_acquisition_unknown'"
                )
            )
    return urls


def select_links(
    db, observation_ids, all_variants=False, *, include_avatars=False, namespace="gig"
):
    media_table, links_table, _, observations_table = _tables(namespace)
    if type(include_avatars) is not bool:
        raise ValueError("invalid_include_avatars")
    rows = []
    for oid in observation_ids:
        if (
            db.execute(
                f"SELECT 1 FROM {observations_table} WHERE observation_id=?", (oid,)
            ).fetchone()
            is None
        ):
            raise ValueError("Unknown observation ID")
        rows += db.execute(
            f"""SELECT l.row_id,l.observation_id,l.url,l.source_path,l.requires_resolution,
          m.row_id,m.kind,m.scope FROM {links_table} l
          JOIN {media_table} m ON m.row_id=l.media_row_id
          WHERE l.observation_id=? AND (? OR m.scope!='seller_avatar')
          ORDER BY m.position,m.row_id,l.row_id""",
            (oid, include_avatars),
        ).fetchall()
    if all_variants:
        return rows
    grouped = {}
    for row in rows:
        grouped.setdefault(row[5], []).append(row)
    selected = []
    for variants in grouped.values():

        def priority(r):
            field = r[3].lower()
            # Use only observed URLs; original is a source label, not a quality guarantee.
            return (
                r[4],
                (
                    0
                    if field.endswith(("videosrc", "stream_url"))
                    else (
                        1
                        if field == "media.original"
                        else 2 if field == "src" else 3 if field == "media.medium" else 4
                    )
                ),
            )

        selected.append(min(variants, key=priority))
    return selected


def download(
    database,
    observation_ids,
    output,
    *,
    max_files=10,
    max_bytes=100 * 1024 * 1024,
    workers=2,
    all_variants=False,
    reuse_existing=False,
    urls=None,
    include_avatars=False,
    namespace="gig",
    stop_requested=None,
    requester=None,
):
    """Download selected observed links; an explicit URL subset never adds sources."""
    _, links_table, events_table, _ = _tables(namespace)
    if stop_requested is not None and not callable(stop_requested):
        raise ValueError("invalid_stop_requested")
    if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
        raise ValueError("invalid_workers")
    if min(max_files, max_bytes) < 1:
        raise ValueError("Positive file/byte/worker limits required")
    if urls is not None:
        if not isinstance(urls, (list, tuple, set)) or any(
            not isinstance(url, str) or not url for url in urls
        ):
            raise ValueError("invalid_urls")
        urls = set(urls)
    if requester is None:
        requester = lambda url, **options: hub_get(
            url, domains=tuple(ALLOWED_HOSTS), max_bytes=min(max_bytes, 256 * 1024 * 1024)
        )
    output = absolute_path(output)
    output.mkdir(parents=True, exist_ok=True)
    with store.connection(database) as db:
        isolated = quarantined_urls(db)
        rows = select_links(
            db,
            observation_ids,
            all_variants,
            include_avatars=include_avatars,
            namespace=namespace,
        )
    if urls is not None:
        rows = [row for row in rows if row[2] in urls]
    grouped = {}
    for row in rows:
        grouped.setdefault(row[2], []).append(row)
    eligible = [(url, links) for url, links in grouped.items() if url not in isolated]
    selected = eligible[:max_files]
    lock = threading.Lock()
    acquisition_unknown = threading.Event()
    caller_stopped = threading.Event()
    consumed = 0
    network_requests = 0

    def should_stop():
        if acquisition_unknown.is_set() or caller_stopped.is_set():
            return True
        if stop_requested is not None and stop_requested():
            caller_stopped.set()
            return True
        return False

    def request_range(url, resume, state, offset):
        """Ask for the next chunk; a server without ranges answers with the full body."""
        chunk = state.get("chunk", RANGE_CHUNK_BYTES)
        if type(chunk) is not int or not MIN_RANGE_CHUNK_BYTES <= chunk <= RANGE_CHUNK_BYTES:
            chunk = RANGE_CHUNK_BYTES
        state["chunk"] = chunk
        try:
            return requester(
                url,
                stream=True,
                timeout=(20, 120),
                allow_redirects=False,
                headers={"Range": f"bytes={offset}-{offset + chunk - 1}"},
            )
        except HTTPFailure as exc:
            if str(exc) in TIME_LIMIT_ERRORS and offset and chunk > MIN_RANGE_CHUNK_BYTES:
                # A slow route: the next attempt asks for less within the same deadline.
                state["chunk"] = max(MIN_RANGE_CHUNK_BYTES, chunk // 2)
                resume.save(state)
            raise

    def ranged(result, resume, state, offset, response):
        """Append verified 206 chunks to the partial file until the body is complete."""
        nonlocal consumed, network_requests
        while True:
            try:
                result["http_status"] = response.status_code
                result["content_type"] = content_type = _media_type(response)
                start, end, total = _content_range(response.headers.get("Content-Range"))
                identity = {
                    "etag": response.headers.get("ETag"),
                    "last_modified": response.headers.get("Last-Modified"),
                }
                if (
                    start != offset
                    or response.headers.get("Content-Encoding") not in (None, "", "identity")
                    or offset
                    and (
                        total != state.get("total")
                        or content_type != state.get("content_type")
                        or any(
                            state.get(key) is not None and state.get(key) != value
                            for key, value in identity.items()
                        )
                    )
                ):
                    # Another object or encoding: never splice bytes; start over next time.
                    resume.discard()
                    raise ValueError("range_mismatch")
                with lock:
                    if total - offset > max_bytes - consumed:
                        raise ValueError("byte_budget_exhausted")
                size = 0
                with resume.part.open("ab" if offset else "wb") as f:
                    for piece in response.iter_content(65536):
                        if not piece:
                            continue
                        with lock:
                            consumed += len(piece)
                            if consumed > max_bytes:
                                raise ValueError("byte_budget_exhausted")
                        if (
                            offset == 0
                            and size == 0
                            and piece.lstrip().lower().startswith((b"<html", b"<!doctype html"))
                        ):
                            raise ValueError("html_instead_of_media")
                        if size + len(piece) > end - start + 1:
                            raise ValueError("range_mismatch")
                        f.write(piece)
                        size += len(piece)
                    f.flush()
                    os.fsync(f.fileno())
            except BaseException:
                # Keep only whole verified chunks: cut any partly written chunk.
                if resume.part.exists() and resume.part.stat().st_size != offset:
                    if offset:
                        with resume.part.open("r+b") as f:
                            f.truncate(offset)
                    else:
                        resume.discard()
                raise
            finally:
                response.close()
            if size != end - start + 1:
                if offset:
                    with resume.part.open("r+b") as f:
                        f.truncate(offset)
                else:
                    resume.discard()
                raise ValueError("incomplete_body")
            offset = end + 1
            state.update(
                url=resume.url,
                total=total,
                received=offset,
                content_type=content_type,
                **identity,
            )
            if offset == total:
                break
            resume.save(state)
            with lock:
                if should_stop():
                    # Completed chunks stay for the next run; no event for this URL.
                    raise _Stopped()
                network_requests += 1
            response = request_range(resume.url, resume, state, offset)
            if response.status_code != 206:
                response.close()
                if response.status_code == 200:
                    resume.discard()
                    raise ValueError("range_mismatch")
                raise ValueError("http_" + str(response.status_code))
        with resume.part.open("rb") as f:
            hex_digest = hashlib.file_digest(f, "sha256").hexdigest()
        target = output / (hex_digest + EXTENSIONS.get(content_type, ".bin"))
        with lock:
            if target.exists():
                with target.open("rb") as f:
                    if hashlib.file_digest(f, "sha256").hexdigest() != hex_digest:
                        raise ValueError("existing_file_hash_mismatch")
                resume.part.unlink()
            else:
                resume.part.replace(target)
        resume.discard()
        result.update(
            status="downloaded",
            byte_size=total,
            file_sha256=hex_digest,
            local_path=str(target),
        )

    def fetch(url, links):
        nonlocal consumed, network_requests
        if should_stop():
            return None
        started = store.utc()
        tmp = output / (".partial-" + uuid.uuid4().hex)
        result = {
            "url": url,
            "started_at": started,
            "status": "failed",
            "http_status": None,
            "content_type": None,
            "byte_size": 0,
            "file_sha256": None,
            "local_path": None,
            "error": None,
            "provider": "hub_cdn",
        }
        try:
            parts = urlsplit(url)
            if any(r[4] for r in links):
                raise ValueError("unresolved_placeholder")
            if (
                parts.scheme != "https"
                or parts.hostname not in ALLOWED_HOSTS
                or parts.username
                or parts.password
            ):
                raise ValueError("unsupported_cdn_host")
            if reuse_existing:
                with store.connection(database) as db:
                    cached = db.execute(
                        f"""SELECT d.download_id,d.local_path,d.file_sha256,d.byte_size,d.content_type
                      FROM {events_table} d JOIN {links_table} l ON l.row_id=d.media_link_id
                      WHERE l.url=? AND d.status IN ('downloaded','reused_in_run','reused_cached')
                      AND d.local_path IS NOT NULL ORDER BY d.finished_at DESC LIMIT 1""",
                        (url,),
                    ).fetchone()
                if cached:
                    path = Path(cached[1])
                    if not path.is_file() and path.parent.name == "files":
                        relocated = output_dir / path.name
                        if relocated.is_file():
                            path = relocated
                    if path.is_file() and path.stat().st_size == cached[3]:
                        with path.open("rb") as f:
                            matches = hashlib.file_digest(f, "sha256").hexdigest() == cached[2]
                        if matches:
                            result.update(
                                status="reused_cached",
                                provider="local_cache",
                                cache_download_id=cached[0],
                                local_path=str(path),
                                file_sha256=cached[2],
                                byte_size=cached[3],
                                content_type=cached[4],
                            )
                            return {**result, "finished_at": store.utc(), "links": links}
            with lock:
                if should_stop():
                    return None
                if consumed >= max_bytes:
                    raise ValueError("byte_budget_exhausted")
                network_requests += 1
            resume = ResumableFile(output, url)
            offset, state = resume.load()
            response = request_range(url, resume, state, offset)
            if response.status_code == 206:
                ranged(result, resume, state, offset, response)
            else:
                if response.status_code == 200 and offset:
                    # The server sent the whole body again; it replaces the partial.
                    resume.discard()
                try:
                    result["http_status"] = response.status_code
                    result["content_type"] = (
                        response.headers.get("Content-Type", "").split(";")[0].lower()
                    )
                    if response.status_code != 200:
                        raise ValueError("http_" + str(response.status_code))
                    content_type = result["content_type"]
                    if not content_type.startswith(
                        ("image/", "video/", "audio/")
                    ) and content_type not in ("application/pdf", "application/octet-stream"):
                        raise ValueError("not_media_content_type")
                    expected = response.headers.get("Content-Length")
                    with lock:
                        if expected and int(expected) > max_bytes - consumed:
                            raise ValueError("byte_budget_exhausted")
                    digest = hashlib.sha256()
                    size = 0
                    with tmp.open("xb") as f:
                        for chunk in response.iter_content(65536):
                            if not chunk:
                                continue
                            with lock:
                                consumed += len(chunk)
                                if consumed > max_bytes:
                                    raise ValueError("byte_budget_exhausted")
                            if size == 0 and chunk.lstrip().lower().startswith(
                                (b"<html", b"<!doctype html")
                            ):
                                raise ValueError("html_instead_of_media")
                            f.write(chunk)
                            digest.update(chunk)
                            size += len(chunk)
                        if size == 0:
                            raise ValueError("empty_media")
                        if (
                            expected
                            and not response.headers.get("Content-Encoding")
                            and size != int(expected)
                        ):
                            raise ValueError("incomplete_body")
                        f.flush()
                        os.fsync(f.fileno())
                    hex_digest = digest.hexdigest()
                    target = output / (hex_digest + EXTENSIONS.get(content_type, ".bin"))
                    with lock:
                        if target.exists():
                            with target.open("rb") as f:
                                if hashlib.file_digest(f, "sha256").hexdigest() != hex_digest:
                                    raise ValueError("existing_file_hash_mismatch")
                            tmp.unlink()
                        else:
                            tmp.replace(target)
                    result.update(
                        status="downloaded",
                        byte_size=size,
                        file_sha256=hex_digest,
                        local_path=str(target),
                    )
                finally:
                    response.close()
        except _Stopped:
            return None
        except Exception as exc:
            if isinstance(exc, HTTPFailure) and str(exc) == "Hub lease acquisition outcome unknown":
                acquisition_unknown.set()
                result["error"] = "hub_acquisition_unknown"
            elif isinstance(exc, HubMaintenance):
                result["error"] = "hub_maintenance"
            elif isinstance(exc, HTTPFailure) and str(exc) in TIME_LIMIT_ERRORS:
                # Retryable: a ranged download keeps every completed chunk.
                result["error"] = str(exc)
            else:
                message = str(exc) if type(exc) is ValueError else ""
                result["error"] = (
                    message
                    if message in SAFE_MEDIA_ERRORS
                    or message.startswith("http_")
                    and len(message) == 8
                    and message[5:].isdigit()
                    else type(exc).__name__
                )
        finally:
            if tmp.exists():
                tmp.unlink()
        result["finished_at"] = store.utc()
        result["links"] = links
        return result

    def admitted():
        for item in selected:
            if should_stop():
                break
            yield item

    events = []
    processed = 0
    for result in bounded_map(lambda item: fetch(*item), admitted(), workers=workers):
        if result is None:
            continue
        processed += 1
        with store.connection(database) as db, db:
            for index, link in enumerate(result["links"]):
                event_id = uuid.uuid4().hex
                status = (
                    "reused_in_run"
                    if index and result["status"] == "downloaded"
                    else result["status"]
                )
                db.execute(
                    f"INSERT INTO {events_table} VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        event_id,
                        link[1],
                        link[0],
                        result["started_at"],
                        result["finished_at"],
                        status,
                        result["http_status"],
                        result["content_type"],
                        result["byte_size"],
                        result["file_sha256"],
                        result["local_path"],
                        result["error"],
                        result["provider"],
                    ),
                )
                events.append(
                    {
                        "download_id": event_id,
                        "media_link_id": link[0],
                        **{k: v for k, v in result.items() if k != "links"},
                        "status": status,
                    }
                )
    complete = processed == len(grouped) and all(e["status"] != "failed" for e in events)
    report = {
        "schema_version": VERSION,
        "kind": "fiverr.media.result",
        "namespace": namespace,
        "ok": complete,
        "requested_observations": observation_ids,
        "selected_links": len(rows),
        "selected_unique_urls": len(grouped),
        "processed_unique_urls": processed,
        "quarantined_unique_urls": len(grouped) - len(eligible),
        "file_limit_reached": len(selected) < len(eligible),
        "received_bytes": consumed,
        "network_requests": network_requests,
        "reuse_existing": reuse_existing,
        "complete": complete,
        "stop_reason": (
            "hub_acquisition_unknown"
            if acquisition_unknown.is_set()
            else "stop_file" if caller_stopped.is_set() else None
        ),
        "byte_limit_note": "Streamed response-body limit; the final received chunk per worker can exceed the limit. Headers, TLS and transport buffering are not measured.",
        "quality": "Only observed variants; original source file quality is not guaranteed.",
        "all_variants": all_variants,
        "include_avatars": include_avatars,
        "events": events,
    }
    report_path = output / ("download-report-" + uuid.uuid4().hex + ".json")
    write_json(report_path, report)
    return {**report, "report_path": str(report_path)}


def download_file(input_path, output_path, **options):
    """Read a receipt/pipeline/media request file, write a report, return its path."""
    request = read_json(input_path)
    kind = request.get("kind")
    version = request.get("schema_version")
    if version != VERSION and not (kind == "fiverr.pipeline.result" and version == 2):
        raise ValueError("unsupported_contract")
    database = options.pop("database", request.get("database", store.DEFAULT_DATABASE))
    if kind == "fiverr.gig.saved":
        ids = [request["observation_id"]]
    elif kind == "fiverr.pipeline.result":
        if version == 1:
            ids = [r["observation_id"] for r in request["results"]]
        else:
            collection_id = request.get("collection_id")
            if not isinstance(collection_id, str) or not collection_id.strip():
                raise ValueError("missing_collection_id")
            if not Path(database).is_file():
                raise ValueError("collection_database_missing")
            with store.connection(database) as db:
                run = db.execute(
                    "SELECT kind FROM collection_runs WHERE run_id=?", (collection_id,)
                ).fetchone()
                if not run or run[0] != "pipeline":
                    raise ValueError("unknown_collection_id")
                ids = [
                    r[0]
                    for r in db.execute(
                        "SELECT observation_id FROM observations WHERE run_id=? AND kind='gig_detail' ORDER BY observation_id",
                        (collection_id,),
                    )
                ]
    elif kind == "fiverr.media.request":
        ids = request["observation_ids"]
    else:
        raise ValueError("unsupported_media_input")
    if not ids:
        raise ValueError("missing_observations")
    output = options.pop(
        "files_directory",
        request.get("files_directory", absolute_path(output_path).parent / "files"),
    )
    report = download(database, ids, output, **options)
    write_json(Path(output_path), report)
    return absolute_path(output_path)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--observation", action="append")
    ap.add_argument(
        "--report", type=Path, help="Output report path; file-mode stdout is this absolute path."
    )
    ap.add_argument(
        "--input", help="Saved-gig/pipeline result or media request JSON; - means stdin."
    )
    ap.add_argument("--database", type=Path, default=store.DEFAULT_DATABASE)
    ap.add_argument(
        "--output",
        type=Path,
        help="Report file with --input; legacy files directory with --observation.",
    )
    ap.add_argument("--files-directory", type=Path)
    ap.add_argument("--max-files", type=int, default=10)
    ap.add_argument("--max-bytes", type=int, default=100 * 1024 * 1024)
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--all-variants", action="store_true")
    ap.add_argument(
        "--reuse-existing",
        action="store_true",
        help="Reuse verified local bytes for exact observed URLs; records a cache event.",
    )
    args = ap.parse_args()
    if args.input:
        output = args.report or args.output
        if output is None:
            ap.error("--input requires --output report.json")
        options = {
            "max_files": args.max_files,
            "max_bytes": args.max_bytes,
            "workers": args.workers,
            "all_variants": args.all_variants,
            "reuse_existing": args.reuse_existing,
        }
        files = args.files_directory or (args.output if args.report else None)
        if files:
            options["files_directory"] = files
        if args.database != store.DEFAULT_DATABASE:
            options["database"] = args.database
        try:
            path = download_file(args.input, output, **options)
            print(str(path))
            return 0 if read_json(path)["ok"] else 2
        except Exception as exc:
            return file_cli_error("fiverr.media.result", exc, output)
    ids = args.observation or []
    if not ids:
        ap.error("Provide --observation or nonempty --input")
    report = download(
        args.database,
        ids,
        args.output or FIVERR_DATA / "media-files",
        max_files=args.max_files,
        max_bytes=args.max_bytes,
        workers=args.workers,
        all_variants=args.all_variants,
        reuse_existing=args.reuse_existing,
    )
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["complete"] else 2


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        raise SystemExit(main())
    except Exception as exc:
        raise SystemExit(cli_error("fiverr.media.result", exc))
