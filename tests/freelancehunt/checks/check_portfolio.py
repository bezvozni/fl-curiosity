import sys
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from fl_curiosity.freelancehunt.parsing.showcase import parse_showcase
from fl_curiosity.freelancehunt.shot import shot_showcase
from fl_curiosity.freelancehunt.urls import youtube_url
from fl_curiosity.freelancehunt.internals.youtube import obtain_youtube
from fl_curiosity.freelancehunt.internals.files import download_files
from fl_curiosity.freelancehunt.legacy.browser import IncompleteFile
from fl_curiosity.tests.paths import FREELANCEHUNT_FIXTURES

URL = "https://freelancehunt.com/ua/showcase/work/example/123.html"
VIDEO = "https://www.youtube.com/watch?v=W0gpJClxeQo"


def raw_page(content):
    return {
        "url": URL,
        "fetched_at": "2026-10-10T00:00:00Z",
        "responses": [],
        "load": {"complete": True, "issues": []},
        "html": '<main><article itemtype="https://schema.org/CreativeWork"><div class="widgets"><h1>Work</h1>'
        + content
        + '</div><span itemprop="author"><meta itemprop="url" content="https://freelancehunt.com/ua/freelancer/example.html"><meta itemprop="name" content="Name"></span></article></main>',
    }


def check_portfolio():
    raw = raw_page(
        '<iframe src="https://www.youtube.com/embed/W0gpJClxeQo"></iframe><a href="https://youtu.be/W0gpJClxeQo">Video</a>'
    )
    result = parse_showcase(raw)
    assert len(result["files"]) == 1 and result["files"][0]["url"] == VIDEO
    assert result["files"][0]["provider"] == "youtube" and not result["references"]
    unknown = parse_showcase(raw_page('<iframe src="https://player.vimeo.com/video/123"></iframe>'))
    assert not unknown["complete"] and unknown["references"][0]["kind"] == "unsupported_external"
    missing = parse_showcase(raw_page('<iframe srcdoc="hello"></iframe>'))
    assert not missing["complete"] and missing["issues"]
    pdf = parse_showcase(
        raw_page(
            '<object data="https://content.freelancehunt.com/snippet/example/123/work.pdf"></object>'
        )
    )
    assert len(pdf["files"]) == 1 and pdf["files"][0]["role"] == "original"
    for bad in [
        "https://youtube.com.evil.test/watch?v=W0gpJClxeQo",
        "https://www.youtube.com/playlist?list=anything",
        "file:///test",
        "https://user:pass@youtu.be/W0gpJClxeQo",
    ]:
        assert youtube_url(bad) is None
    for url in [
        "https://youtu.be/W0gpJClxeQo",
        "https://www.youtube-nocookie.com/embed/W0gpJClxeQo",
        "https://www.youtube.com/shorts/W0gpJClxeQo",
    ]:
        assert youtube_url(url) == VIDEO
    used = {}

    def fetch(url, **options):
        used.update(options)
        return raw

    shot_showcase(URL, fetch=fetch)
    assert used["prepare"].__module__ == "fl_curiosity.freelancehunt.fetch.showcase"
    saved = FREELANCEHUNT_FIXTURES / "data/portfolio-youtube-raw.json"
    if saved.exists():
        actual = parse_showcase(json.loads(saved.read_text(encoding="utf-8")))
        assert len(actual["files"]) == 1 and actual["files"][0]["url"] == VIDEO
        print("PASS: real Freelancehunt YouTube work, iframe/link deduplication")
    print(
        "PASS: portfolio spec dispatch, YouTube aliases, unsupported iframe, missing source, PDF, input validation"
    )


def check_downloader():
    proxy = {"server": "http://proxy.test:10001", "username": "a@b", "password": "x:y"}
    seen = {}

    class Client:
        def __init__(self, options):
            seen.update(options)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def extract_info(self, url, download):
            assert url == VIDEO and download
            path = Path(seen["outtmpl"].replace("%(ext)s", "mp4"))
            path.write_bytes(b"completed-file")
            seen["post_hooks"][0](str(path))
            return {
                "id": "W0gpJClxeQo",
                "title": "Video title",
                "duration": 3,
                "vcodec": "h264",
                "acodec": "aac",
            }

    with (
        patch.dict(sys.modules, {"yt_dlp": SimpleNamespace(YoutubeDL=Client)}),
        patch("fl_curiosity.freelancehunt.internals.youtube.shutil.which", return_value="ffmpeg"),
    ):
        value = obtain_youtube(VIDEO, proxy=proxy, max_bytes=100)
        assert (
            value["body"] == b"completed-file" and value["suggested_filename"] == "Video title.mp4"
        )
        assert seen["proxy"] == "http://a%40b:x%3Ay@proxy.test:10001" and seen["noplaylist"]
        assert value["media_metadata"]["id"] == "W0gpJClxeQo"
        assert not Path(seen["outtmpl"]).parent.exists()
        try:
            obtain_youtube(VIDEO, proxy=None, max_bytes=100)
        except ValueError:
            pass
        else:
            raise AssertionError("Direct connection permitted without session proxy")
        try:
            obtain_youtube(VIDEO, proxy=proxy, max_bytes=5)
        except ValueError:
            pass
        else:
            raise AssertionError("Oversized output accepted")

    class Blocked(Client):
        def extract_info(self, url, download):
            raise RuntimeError("Sign in to confirm you're not a bot https://secret.example/token")

    with (
        patch.dict(sys.modules, {"yt_dlp": SimpleNamespace(YoutubeDL=Blocked)}),
        patch("fl_curiosity.freelancehunt.internals.youtube.shutil.which", return_value="ffmpeg"),
    ):
        try:
            obtain_youtube(VIDEO, proxy=proxy, max_bytes=100)
        except IncompleteFile as error:
            assert error.details == {"provider": "youtube", "reason": "bot_check"}
        else:
            raise AssertionError("Blocked video accepted")
    print(
        "PASS: downloader contract, session proxy, size bound, metadata, temporary cleanup, sanitized bot_check (mocked transport)"
    )


def check_page_spec():
    from playwright.sync_api import sync_playwright
    from fl_curiosity.freelancehunt.fetch.showcase import prepare_portfolio

    with sync_playwright() as api:
        browser = api.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page()
        page.route("**/*", lambda route: route.abort())
        page.set_content(
            raw_page(
                '<div style="height:1200px"></div><iframe src="about:blank"></iframe><button>Reveal another file</button>'
            )["html"]
        )
        issues = []
        result = prepare_portfolio(page, [], issues, lambda: None, time.monotonic() + 10)
        assert result["elements"][0]["tag"] == "iframe" and result["actions"]
        assert issues[0]["portfolio_controls_need_handler"][0]["text"] == "Reveal another file"
        browser.close()
    print("PASS: actual Chrome spec, media reveal and explicit unhandled controls")


if __name__ == "__main__":
    check_portfolio()
    check_downloader()
    check_page_spec()
