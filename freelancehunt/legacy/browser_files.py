import time
from urllib.parse import urlsplit

from ..internals.youtube import obtain_youtube
from .browser import IncompleteFile, read_loaded_file


def obtain_file(page, captured, asset, *, max_bytes):
    if asset.get("provider") == "youtube":
        return obtain_youtube(
            asset["url"], proxy=getattr(page, "file_proxy", None), max_bytes=max_bytes
        )
    try:
        loaded = read_loaded_file(captured, asset["url"], max_bytes=max_bytes)
    except IncompleteFile:
        loaded = None
    if loaded is not None:
        return loaded
    if type(asset.get("source_bid_id")) is int and type(asset.get("source_work_id")) is int:
        example = page.locator(
            f'article#bid-{asset["source_bid_id"]} [data-action="view-snippet"][data-snippet-id="{asset["source_work_id"]}"]'
        )
        if example.count():
            before = len(captured["ui_responses"])
            example.first.click(timeout=5000)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                page.wait_for_timeout(250)
                if any(r["status"] >= 400 for r in captured["ui_responses"][before:]):
                    break
                try:
                    loaded = read_loaded_file(captured, asset["url"], max_bytes=max_bytes)
                except IncompleteFile:
                    break
                if loaded is not None:
                    return loaded
            failed = [r for r in captured["ui_responses"][before:] if r["status"] >= 400]
            if failed:
                raise IncompleteFile(
                    "Work dialog request failed",
                    {
                        "ui_responses": failed,
                        "challenge_detected": any(
                            r.get("cf_mitigated") == "challenge" for r in failed
                        ),
                    },
                )
    video = page.locator("video")
    index = video.evaluate_all(
        '(nodes, url) => nodes.findIndex(v => v.currentSrc === url || [...v.querySelectorAll("source")].some(s => s.src === url))',
        asset["url"],
    )
    if index >= 0:
        return obtain_video(video.nth(index), page, captured, asset, max_bytes=max_bytes)
    close_gallery(page)
    links = page.locator("a[href]")
    index = links.evaluate_all("(nodes, url) => nodes.findIndex(a => a.href === url)", asset["url"])
    if index >= 0 and links.nth(index).is_visible():
        link = links.nth(index)
        gallery = "photoswipe" in (link.get_attribute("class") or "").split()
        try:
            link.click(timeout=5000)
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                page.wait_for_timeout(200)
                loaded = read_loaded_file(captured, asset["url"], max_bytes=max_bytes)
                if loaded is not None:
                    return loaded
        finally:
            if gallery and not page.is_closed():
                try:
                    close_gallery(page)
                except Exception as error:
                    if loaded is None:
                        raise
                    loaded["action_issues"] = [{"gallery_close": type(error).__name__}]

    preview = asset.get("discovered_url")
    if (
        preview
        and preview != asset["url"]
        and urlsplit(preview).hostname == "content.freelancehunt.com"
    ):
        candidate = read_loaded_file(captured, preview, max_bytes=max_bytes)
        if candidate is not None:
            raise ValueError("Preview is loaded; original is not. Quality choice required")
    raise ValueError("File is not loaded; no verified page action supplied it")


def close_gallery(page):
    gallery = page.locator(".pswp--open")
    if not gallery.count():
        return
    if gallery.first.evaluate("node => node.classList.contains('pswp')"):
        page.wait_for_function(
            "() => !document.querySelector('.pswp--open') || document.querySelector('.pswp--open').classList.contains('pswp--ui-visible')",
            timeout=5000,
        )
    close = gallery.locator("button.pswp__button--close")
    if close.count() and close.first.is_visible():
        close.first.click(timeout=5000)
    else:
        page.keyboard.press("Escape")
    gallery.first.wait_for(state="hidden", timeout=5000)


def obtain_video(video, page, captured, asset, *, max_bytes):
    previous = video.evaluate("(v) => ({paused:v.paused,muted:v.muted})")
    try:
        video.evaluate("(v) => {v.muted=true; v.play().catch(()=>{});}")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            page.wait_for_timeout(250)
            try:
                loaded = read_loaded_file(captured, asset["url"], max_bytes=max_bytes)
            except IncompleteFile:
                continue
            if loaded is not None:
                return loaded
        state = video.evaluate(
            "(v) => ({time:v.currentTime,duration:Number.isFinite(v.duration)?v.duration:null,paused:v.paused,ready:v.readyState,network:v.networkState,error:v.error?{code:v.error.code,message:v.error.message}:null,buffered:[...Array(v.buffered.length)].map((_,i)=>[v.buffered.start(i),v.buffered.end(i)])})"
        )
        ranges = [
            {
                "status": r.status,
                "range": r.headers.get("content-range"),
                "length": r.headers.get("content-length"),
            }
            for r in captured["responses"].get(asset["url"], [])
        ]
        raise IncompleteFile(
            "Complete video bytes were not captured within 20 seconds",
            {"player": state, "responses": ranges},
        )
    finally:
        video.evaluate("(v, old) => {if(old.paused)v.pause(); v.muted=old.muted;}", previous)
