"""Downloading one whole file through a site adapter, in ranges the gateway can carry.

A file is read in CHUNK ranges (one ranged GET must fit the gateway's request time); the
adapter's get(url, headers) does the request. An answer that is a page instead of a file, an
inconsistent range or a file over MAX_BYTES is an error, never a saved file.
"""

import re
from urllib.parse import urlsplit

MAX_BYTES = 256 * 1024 * 1024
CHUNK = 8 * 1024 * 1024
MEDIA_PREFIXES = ("image/", "video/", "audio/")
MEDIA_TYPES = ("application/pdf", "application/octet-stream")
PAGE_TYPES = ("text/html", "application/xhtml+xml", "application/json")


def content_type(headers, any_type):
    value = (headers.get("content-type") or "").split(";")[0].strip().lower()
    if value in PAGE_TYPES:
        raise ValueError("page_instead_of_file")
    if not any_type and not value.startswith(MEDIA_PREFIXES) and value not in MEDIA_TYPES:
        raise ValueError("not_media_content_type")
    return value or "application/octet-stream"


def content_range(value):
    """(start, end, total) of 'bytes start-end/total'."""
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", value or "")
    if match is None:
        raise ValueError("range_mismatch")
    start, end, total = (int(part) for part in match.groups())
    if not start <= end < total:
        raise ValueError("range_mismatch")
    return start, end, total


def download(url, *, hosts, get, any_type=False):
    """(bytes, content type) of a whole file on one of hosts; any_type: not only media."""
    if urlsplit(url).hostname not in hosts:
        raise ValueError("not_a_file_host")
    chunks, offset, kind = [], 0, None
    while True:
        response = get(url, {"Range": f"bytes={offset}-{offset + CHUNK - 1}"})
        headers = {str(k).lower(): v for k, v in response.headers.items()}
        kind = kind or content_type(headers, any_type)
        if response.status == 200 and offset == 0:
            data = response.body
            break
        if response.status != 206:
            raise ValueError(f"http_{response.status}")
        start, end, total = content_range(headers.get("content-range"))
        if start != offset or len(response.body) != end - start + 1:
            raise ValueError("range_mismatch")
        if total > MAX_BYTES:
            raise ValueError("file_too_large")
        chunks.append(response.body)
        offset = end + 1
        if offset == total:
            data = b"".join(chunks)
            break
    if not data:
        raise ValueError("empty_file")
    if data[:64].lstrip().lower().startswith((b"<html", b"<!doctype html")):
        raise ValueError("html_instead_of_file")
    return data, kind
