"""Freelancehunt site adapter: how to ask the gateway for Freelancehunt pages, API and files.

The gateway does the network, sessions, Cloudflare and CAPTCHA (gateway.py); shots and kinds
only parse. This file knows Freelancehunt's side: its hosts, that the reviews endpoint answers
JSON only to an XHR request, that files live on content.freelancehunt.com and that a portfolio
video on YouTube is downloaded by yt-dlp through a proxy of the gateway.
"""

import mimetypes
import shutil
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from ..files import IncompleteFile
from ..gateway import HTTPFailure, Pace, fetch, fetch_with_headers, session_proxy
from ..paths import FREELANCEHUNT_DATA
from .urls import youtube_url

HOSTS = ("freelancehunt.com", "api.freelancehunt.com")
FILE_HOSTS = ("content.freelancehunt.com",)
YOUTUBE = (
    "youtube.com",
    "www.youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
    "googlevideo.com",
    "ytimg.com",
)
REVIEW_HEADERS = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"}
# STUB until the gateway paces Freelancehunt itself (docs/gateway-requests.md, request 2).
PACE = Pace(1)


def on(response, hosts):
    if urlsplit(response.url).hostname not in hosts:
        raise HTTPFailure("Redirect outside Freelancehunt", body=response.body, status_code=302)
    return response


def get(url):
    """A page of freelancehunt.com or an answer of api.freelancehunt.com."""
    PACE.wait()
    return on(fetch(url), HOSTS)


def reviews(url):
    """One page of the reviews endpoint, asked as the site's own script asks it.

    STUB: request headers need a gateway session until /v1/fetch takes them
    (docs/gateway-requests.md, request 1).
    """
    PACE.wait()
    return on(fetch_with_headers("freelancehunt", url, headers=REVIEW_HEADERS), HOSTS)


def file(url):
    """An attachment from content.freelancehunt.com."""
    PACE.wait()
    return on(fetch(url), FILE_HOSTS)


def youtube_proxy():
    """STUB: a gateway proxy for yt-dlp (docs/gateway-requests.md, request 3)."""
    return session_proxy("freelancehunt", domains=YOUTUBE)


def youtube(url, *, max_bytes):
    """A portfolio video from YouTube, downloaded by yt-dlp through a gateway proxy."""
    from yt_dlp import YoutubeDL

    target = youtube_url(url)
    if not target:
        raise ValueError("Expected one YouTube video")
    proxy = youtube_proxy()
    if not proxy:
        raise ValueError("YouTube requires a gateway proxy")
    if not shutil.which("ffmpeg"):
        raise ValueError("ffmpeg is required for video and audio merging")
    started = time.monotonic()
    received = {}
    finished = []
    reason = None

    class Logger:
        def debug(self, message):
            pass

        def warning(self, message):
            pass

        def error(self, message):
            pass  # Сырые ошибки библиотеки могут содержать адрес прокси и подписанные URL.

    def progress(event):
        nonlocal reason
        received[event.get("filename", "")] = event.get("downloaded_bytes", 0)
        if sum(received.values()) > max_bytes or time.monotonic() - started > 180:
            reason = "download_limit"
            raise ValueError("YouTube download limit reached")

    def selected(info, *, incomplete):
        nonlocal reason
        if info.get("is_live"):
            reason = "live_stream"
            return "Live streams are not finite portfolio files"

    directory = FREELANCEHUNT_DATA / "tmp"
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="fh-youtube-", dir=directory) as folder:
        options = {
            "proxy": proxy,
            "noplaylist": True,
            "format": "bv*+ba/b",
            "outtmpl": str(Path(folder) / "media.%(ext)s"),
            "cachedir": False,
            "quiet": True,
            "noprogress": True,
            "logger": Logger(),
            "socket_timeout": 20,
            "retries": 1,
            "extractor_retries": 1,
            "fragment_retries": 1,
            "concurrent_fragment_downloads": 1,
            "max_filesize": max_bytes,
            "progress_hooks": [progress],
            "match_filter": selected,
            "post_hooks": [lambda path: finished.append(path)],
        }
        try:
            with YoutubeDL(options) as client:
                info = client.extract_info(target, download=True)
        except Exception as error:
            message = str(error).lower()
            categories = [
                ("confirm you", "bot_check"),
                ("sign in", "authentication_required"),
                ("403", "http_403"),
                ("429", "rate_limited"),
                ("javascript", "javascript_runtime"),
                ("unavailable", "unavailable"),
                ("timed out", "network_timeout"),
                ("certificate", "tls_error"),
                ("proxy", "proxy_error"),
            ]
            cause = next(
                (code for text, code in categories if text in message), type(error).__name__
            )
            raise IncompleteFile(
                "YouTube download failed", {"provider": "youtube", "reason": reason or cause}
            ) from None
        if not info or info.get("_type") in ("playlist", "multi_video") or not finished:
            raise IncompleteFile(
                "YouTube produced no completed media file",
                {"provider": "youtube", "reason": reason or "no_output"},
            )
        path = Path(finished[-1]).resolve()
        if (
            not path.is_relative_to(Path(folder).resolve())
            or not path.is_file()
            or not 0 < path.stat().st_size <= max_bytes
        ):
            raise ValueError("Invalid YouTube output file")
        metadata = {
            key: info.get(key)
            for key in (
                "id",
                "title",
                "duration",
                "width",
                "height",
                "fps",
                "format_id",
                "vcodec",
                "acodec",
            )
        }
        return {
            "body": path.read_bytes(),
            "status": 200,
            "method": "yt_dlp",
            "headers": {
                "content-type": mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            },
            "suggested_filename": str(info.get("title") or info["id"]) + path.suffix,
            "media_metadata": metadata,
        }
