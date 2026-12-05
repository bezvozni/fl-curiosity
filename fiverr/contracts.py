"""Versioned JSON contracts and CLI IO; no network or database access."""

from contextlib import contextmanager
import os
import hashlib
import json
import re
from urllib.parse import urlsplit
from pathlib import Path
import sys
import uuid
import time
from datetime import datetime, timezone
from ..artifacts import absolute_path, read_json, write_json, run_lock

VERSION = 1
RAW = "fiverr.gig.raw"
PARSED = "fiverr.gig.parsed"


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def identity(*parts):
    return hashlib.sha256(encode(parts).encode()).hexdigest()


def utc():
    return datetime.now(timezone.utc).isoformat()


def emit(value, output=None):
    if output:
        write_json(output, value)
    print(json.dumps(value, ensure_ascii=False))


def gig_file_name(value, stage):
    raw = value.get("raw", value)
    general = (raw.get("payload") or {}).get("general", {})
    url = raw.get("url") or raw.get("details_url", "")
    seller = urlsplit(url).path.strip("/").split("/")[0] or "unknown"
    gid = general.get("gigId") or raw.get("gig_id") or ("url-" + identity(url)[:12])
    try:
        stamp = (
            datetime.fromisoformat(raw["observed_at"])
            .astimezone(timezone.utc)
            .strftime("%Y%m%dT%H%M%S%fZ")
        )
    except (KeyError, TypeError, ValueError):
        stamp = "undated"
    token = identity(raw.get("acquisition_id") or value.get("observation_id") or value)[:20]
    safe = lambda part: re.sub(r"[^A-Za-z0-9_-]", "_", str(part))[:32]
    return f"gig-{safe(gid)}__{safe(seller)}__{stamp}__{token}__{stage}.json"


def artifact_path(output_path, value, stage):
    # Output is a filename hint; canonical identity replaces its basename.
    return absolute_path(output_path).parent / gig_file_name(value, stage)


def save_artifact(output_path, value, stage):
    path = artifact_path(output_path, value, stage)
    with run_lock(path.parent / ".artifact-write", wait_seconds=30):
        if path.exists():
            if read_json(path) != value:
                raise ValueError("artifact_already_exists_with_different_data")
        else:
            write_json(path, value)
    return path


def require(envelope, kind):
    if (
        not isinstance(envelope, dict)
        or envelope.get("schema_version") != VERSION
        or envelope.get("kind") != kind
    ):
        raise ValueError("unsupported_contract")
    if envelope.get("ok") is not True:
        raise ValueError("upstream_failed")
    for key in ("acquisition_id", "url", "observed_at", "provider"):
        if not isinstance(envelope.get(key), str) or not envelope[key]:
            raise ValueError("missing_" + key)
    return envelope


def cli_error(stage, exc):
    code = (
        str(exc)
        if type(exc) is ValueError and str(exc).replace("_", "").isalnum()
        else type(exc).__name__
    )
    emit({"schema_version": VERSION, "kind": stage, "ok": False, "error": code})
    return 2


def file_cli_error(stage, exc, output_path):
    import uuid

    code = (
        str(exc)
        if type(exc) is ValueError and str(exc).replace("_", "").isalnum()
        else type(exc).__name__
    )
    path = Path(output_path).resolve().parent / ("error-" + uuid.uuid4().hex + ".json")
    write_json(path, {"schema_version": VERSION, "kind": stage, "ok": False, "error": code})
    print(str(path))
    return 2
