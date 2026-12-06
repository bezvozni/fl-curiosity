"""Fiverr site adapter: how to ask the gateway for Fiverr pages and CDN files.

The gateway does the network (gateway.py); parsers in kinds/ only parse. This file knows
Fiverr's side: which hosts are Fiverr's, that media lives on the Cloudinary CDN and comes in
8 MB ranges (one ranged GET must fit the gateway's request time), and what a media answer
must look like.
"""

import re
from urllib.parse import urlsplit

from ..gateway import HTTPFailure, Pace, fetch, fetch_with_headers
from .urls import DOMAINS

MEDIA_HOSTS = ("fiverr-res.cloudinary.com",)
MEDIA_MAX_BYTES = 256 * 1024 * 1024
MEDIA_CHUNK = 8 * 1024 * 1024
# STUB until the gateway paces Fiverr itself (docs/gateway-requests.md, request 2).
PACE = Pace(0.2)


def get(url):
    """One Fiverr page or API answer; HTTPFailure for an error status or a foreign redirect."""
    PACE.wait()
    response = fetch(url)
    if urlsplit(response.url).hostname not in DOMAINS:
        raise HTTPFailure("Redirect outside Fiverr", body=response.body, status_code=302)
    return response


def media_type(headers):
    value = (headers.get("content-type") or "").split(";")[0].strip().lower()
    if not value.startswith(("image/", "video/", "audio/")) and value not in (
        "application/pdf",
        "application/octet-stream",
    ):
        raise ValueError("not_media_content_type")
    return value


def content_range(value):
    """(start, end, total) of 'bytes start-end/total'."""
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", value or "")
    if match is None:
        raise ValueError("range_mismatch")
    start, end, total = (int(part) for part in match.groups())
    if not start <= end < total:
        raise ValueError("range_mismatch")
    return start, end, total


def media(url, *, get=None):
    """(bytes, content type) of a whole CDN file, read in MEDIA_CHUNK ranges.

    STUB: the CDN host and the Range header need a gateway session until /v1/fetch takes
    both (docs/gateway-requests.md, request 1).
    """
    if urlsplit(url).hostname not in MEDIA_HOSTS:
        raise ValueError("not_a_fiverr_media_host")
    get = get or (
        lambda address, headers: fetch_with_headers(
            "fiverr", address, headers=headers, domains=MEDIA_HOSTS, max_bytes=MEDIA_MAX_BYTES
        )
    )
    chunks, offset, kind = [], 0, None
    while True:
        response = get(url, {"Range": f"bytes={offset}-{offset + MEDIA_CHUNK - 1}"})
        headers = {str(k).lower(): v for k, v in response.headers.items()}
        kind = kind or media_type(headers)
        if response.status == 200 and offset == 0:
            data = response.body
            break
        if response.status != 206:
            raise ValueError(f"http_{response.status}")
        start, end, total = content_range(headers.get("content-range"))
        if start != offset or len(response.body) != end - start + 1:
            raise ValueError("range_mismatch")
        if total > MEDIA_MAX_BYTES:
            raise ValueError("media_too_large")
        chunks.append(response.body)
        offset = end + 1
        if offset == total:
            data = b"".join(chunks)
            break
    if not data:
        raise ValueError("empty_media")
    if data[:64].lstrip().lower().startswith((b"<html", b"<!doctype html")):
        raise ValueError("html_instead_of_media")
    return data, kind
