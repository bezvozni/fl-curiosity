import hashlib
import mimetypes
import os
import re
import tempfile
import unicodedata
from email.message import Message
from pathlib import Path
from urllib.parse import unquote, urlsplit

MAX_BYTES = 256 * 1024 * 1024
from ...paths import FREELANCEHUNT_DATA

ROOT = FREELANCEHUNT_DATA


def download_files(collection, *, read_file, root=ROOT, max_bytes=MAX_BYTES):
    result = dict(collection)
    result["downloads"] = []
    if not collection["files"]:
        return result  # Пустой результат не создаёт папку на диске.
    directory = collection_directory(collection, root)
    directory.mkdir(parents=True, exist_ok=True)
    used_names = set()
    for number, asset in enumerate(collection["files"], 1):
        result["downloads"].append(
            download_one(
                asset,
                read_file=read_file,
                directory=directory,
                root=root,
                fallback=collection["title"] + " - " + str(number),
                max_bytes=max_bytes,
                used_names=used_names,
            )
        )
    result["complete"] = bool(collection["complete"]) and all(
        x["status"] == "downloaded" for x in result["downloads"]
    )
    return result


def readable(value, fallback="file", limit=65):
    value = unicodedata.normalize("NFC", str(value or ""))
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", value)
    value = re.sub(r"\s+", " ", value).strip(" .")[:limit].rstrip(" .")
    if not value or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", value):
        value = fallback
    return value


def collection_directory(data, root):
    root = Path(root).resolve()
    if data["kind"] == "project_files":
        owner = data["employer"]
        identity = unquote(urlsplit(owner["url"]).path.rsplit("/", 1)[-1]).removesuffix(".html")
        parts = (
            "projects",
            readable(identity),
            readable(data["title"], limit=48) + " [" + str(data["project_id"]) + "]",
        )
    else:
        owner = data["freelancer"]
        identity = unquote(urlsplit(owner["url"]).path.rsplit("/", 1)[-1]).removesuffix(".html")
        if data["kind"] == "showcase":
            parts = (
                "freelancers",
                readable(identity),
                "portfolio",
                readable(data["title"], limit=48) + " [" + str(data["source_id"]) + "]",
            )
        else:
            parts = (
                "freelancers",
                readable(identity),
                "portfolio",
                "bids",
                readable(data["title"], limit=40) + " [" + str(data["project_id"]) + "]",
                "bid-" + str(data["bid_id"]),
            )
    path = root.joinpath("downloads", "freelancehunt", *parts).resolve()
    if not path.is_relative_to(root / "downloads"):
        raise ValueError("Download path outside root")
    return path


def download_one(asset, *, read_file, directory, root, fallback, max_bytes, used_names=None):
    result = {**asset, "status": "error", "local_path": None}
    try:
        target = asset["url"]
        response = read_file(asset, max_bytes)
        if response is None:
            raise ValueError("File is not loaded")
        result["http_status"] = response["status"]
        result["acquisition"] = response["method"]
        if "media_metadata" in response:
            result["media_metadata"] = response["media_metadata"]
        if "range_count" in response:
            result["range_count"] = response["range_count"]
        if response.get("action_issues"):
            result["action_issues"] = response["action_issues"]
        if response["status"] not in (200, 206):
            raise ValueError("Download HTTP error")
        headers = response["headers"]
        mime = headers.get("content-type", "").split(";")[0].lower()
        if mime in ("text/html", "application/xhtml+xml", "application/json"):
            raise ValueError("Non-file response")
        size = headers.get("content-length")
        if size and int(size) > max_bytes:
            raise ValueError("File exceeds byte limit")
        body = response["body"]
        if (
            not body
            or len(body) > max_bytes
            or body.lstrip()[:80].lower().startswith((b"<!doctype html", b"<html"))
        ):
            raise ValueError("Empty, oversized or HTML response")
        if size and "content-encoding" not in headers and len(body) != int(size):
            raise ValueError("Truncated download")
        digest = hashlib.sha256(body).hexdigest()
        message = Message()
        message["content-disposition"] = headers.get("content-disposition", "")
        server_name = (
            response.get("suggested_filename")
            or message.get_filename()
            or unquote(urlsplit(target).path.rsplit("/", 1)[-1])
        )
        suffix = mimetypes.guess_extension(mime) or Path(server_name).suffix.lower()
        if suffix == ".jpe":
            suffix = ".jpg"
        if not re.fullmatch(r"\.[a-zA-Z0-9]{1,8}", suffix or ""):
            suffix = ".bin"
        source_stem = Path(server_name).stem
        opaque = bool(
            re.search(r"[a-fA-F0-9]{16,}", source_stem)
        ) or source_stem.lower().startswith(("gemini_generated", "grok_video"))
        desired = asset.get("name") or (fallback if opaque else server_name)
        stem = readable(Path(desired or fallback).stem, readable(fallback), limit=65)
        directory = Path(directory).resolve()
        used_names = used_names if used_names is not None else set()
        for index in range(1, 10000):
            tail = "" if index == 1 else " (" + str(index) + ")"
            destination = directory / (stem + tail + suffix)
            if destination.name.casefold() not in used_names:
                used_names.add(destination.name.casefold())
                break
        else:
            raise RuntimeError("Filename collision limit")
        if destination.is_symlink() or not destination.resolve().is_relative_to(
            (Path(root) / "downloads").resolve()
        ):
            raise ValueError("Unexpected download destination")
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=directory, prefix=".download-", delete=False
            ) as stream:
                temporary = Path(stream.name)
                stream.write(body)
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(destination)  # Перезапись после получения и проверки полного файла.
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        result.update(
            status="downloaded",
            local_path=destination.relative_to(Path(root).resolve()).as_posix(),
            original_name=server_name,
            filename=destination.name,
            mime_type=mime,
            bytes=len(body),
            sha256=digest,
        )
    except Exception as error:
        if getattr(error, "details", None):
            result["diagnostics"] = error.details
        result["error"] = str(error) if isinstance(error, ValueError) else type(error).__name__
    return result
