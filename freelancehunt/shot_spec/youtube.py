import re
import time
import mimetypes
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit, parse_qs, quote
from ...files import IncompleteFile


def youtube_url(url):
    target = urlsplit(url)
    if target.scheme not in ("http", "https") or target.username or target.password:
        return None
    host = target.hostname
    if host == "youtu.be":
        identity = target.path.strip("/")
    elif host in (
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "youtube-nocookie.com",
        "www.youtube-nocookie.com",
    ):
        identity = (
            parse_qs(target.query).get("v", [""])[0]
            if target.path == "/watch"
            else (
                target.path.rsplit("/", 1)[-1]
                if target.path.startswith(("/embed/", "/shorts/", "/live/"))
                else ""
            )
        )
    else:
        return None
    return (
        "https://www.youtube.com/watch?v=" + identity
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", identity)
        else None
    )


def obtain_youtube(url, *, proxy, max_bytes):
    from yt_dlp import YoutubeDL

    target = youtube_url(url)
    if not target:
        raise ValueError("Expected one YouTube video")
    if not proxy:
        raise ValueError("YouTube requires the session proxy")
    if not shutil.which("ffmpeg"):
        raise ValueError("ffmpeg is required for video and audio merging")
    server = urlsplit(proxy["server"])
    proxy_url = f"{server.scheme}://{quote(proxy['username'], safe='')}:{quote(proxy['password'], safe='')}@{server.netloc}"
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

    from ...paths import FREELANCEHUNT_DATA

    directory = FREELANCEHUNT_DATA / "tmp"
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="fh-youtube-", dir=directory) as folder:
        options = {
            "proxy": proxy_url,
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
