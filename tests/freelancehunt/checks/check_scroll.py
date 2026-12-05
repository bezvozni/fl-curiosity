import sys
import time
from pathlib import Path
from playwright.sync_api import sync_playwright
from fl_curiosity.freelancehunt.legacy.browser import smooth_scroll


def check_scroll():
    with sync_playwright() as api:
        browser = api.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 800, "height": 200})
        page.route("**/*", lambda route: route.abort())
        page.set_content(
            "<!doctype html><style>html{scroll-behavior:smooth}body{margin:0;height:1000px}</style>"
        )
        page.evaluate(
            "window.samples=[];addEventListener('scroll',()=>samples.push([performance.now(),scrollY]))"
        )
        result = smooth_scroll(page, speed=800, max_seconds=5)
        assert result["reason"] == "returned_to_top" and page.evaluate("scrollY") <= 1
        points = page.evaluate("samples")

        def measured(direction):
            segments = [
                (b[1] - a[1], b[0] - a[0])
                for a, b in zip(points, points[1:])
                if 150 < a[1] < 650 and 150 < b[1] < 650 and (b[1] - a[1]) * direction > 0
            ]
            return abs(sum(d for d, t in segments)) / sum(t for d, t in segments) * 1000

        down, up = measured(1), measured(-1)
        assert 1.8 < down / up < 2.2, (down, up)
        assert page.evaluate("document.documentElement.style.scrollBehavior") == ""
        count = page.evaluate("samples.length")
        assert smooth_scroll(page, speed=800, max_seconds=5)["reason"] == "already_scrolled"
        page.wait_for_timeout(250)
        assert page.evaluate("scrollY") == 0 and page.evaluate("samples.length") == count
        page.goto("about:blank")
        page.set_content("<!doctype html><style>body{margin:0;height:50000px}</style>")
        page.evaluate(
            "window.samples=[];addEventListener('scroll',()=>samples.push([performance.now(),scrollY]))"
        )
        started = time.monotonic()
        result = smooth_scroll(page, speed=800, max_seconds=1.2, deadline=time.monotonic() + 5)
        assert (
            result["return_complete"] and not result["complete"] and page.evaluate("scrollY") == 0
        )
        assert time.monotonic() - started < 1.8
        assert max(point[1] for point in page.evaluate("samples")) < 500
        page.goto("about:blank")
        page.set_content("<!doctype html><style>body{margin:0;height:1000px}</style>")
        page.evaluate("scrollTo(0,800)")
        result = smooth_scroll(page, speed=800, max_seconds=0.5)
        assert result["return_complete"] and page.evaluate("scrollY") == 0
        page.goto("about:blank")
        page.set_content("<!doctype html><body>Short page</body>")
        assert smooth_scroll(page, max_seconds=1)["reason"] == "no_scroll_area"
        browser.close()
    print(
        f"PASS: down {down:.0f}px/s, up {up:.0f}px/s; return to top and stay, no second pass, bounded excursion, starting below top, short page"
    )


if __name__ == "__main__":
    check_scroll()
