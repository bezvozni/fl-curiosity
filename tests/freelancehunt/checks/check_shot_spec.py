import sys
from pathlib import Path

import base64
from playwright.sync_api import sync_playwright
from fl_curiosity.freelancehunt.browser import (
    capture_files,
    read_loaded_file,
    inspect_page,
    IncompleteFile,
)
from fl_curiosity.freelancehunt.shot_spec.files import obtain_file
from fl_curiosity.freelancehunt.collect_projects import collect_projects
from fl_curiosity.freelancehunt.shot_project import shot_project
from fl_curiosity.freelancehunt.shot_employer import shot_employer
from fl_curiosity.freelancehunt.shot_freelancer import shot_freelancer

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl6rZsAAAAASUVORK5CYII="
)
URL = "https://content.freelancehunt.com/snippet/test/1/image.png"


def check_spec():
    for fn in (shot_project, shot_employer, shot_freelancer):
        try:
            fn("https://evil.test", fetch=lambda **kw: None)
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid URL accepted")
    assert collect_projects(
        192,
        fetch=lambda *args, **kwargs: {
            "html": '<h1>Projects</h1><article class="project-card"><a class="project-link" href="/project/test/123.html">Test</a><a class="project-skill" href="/ua/projects/skill/ai/192.html">AI</a></article>',
            "url": "https://freelancehunt.com/projects",
        },
    ) == [{"url": "https://freelancehunt.com/project/test/123.html", "category_ids": [192]}]
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        context = browser.new_context()
        page = context.new_page()
        counts = {}

        def serve(route):
            url = route.request.url
            counts[url] = counts.get(url, 0) + 1
            if "/showcase/data/" in url:
                route.fulfill(
                    status=403,
                    headers={"content-type": "text/html", "cf-mitigated": "challenge"},
                    body="<title>Just a moment...</title>",
                )
            elif "content.freelancehunt.com" in url:
                if "partial" in url:
                    route.fulfill(
                        status=206,
                        headers={"content-type": "video/mp4", "content-range": "bytes 0-2/100"},
                        body=b"abc",
                    )
                else:
                    route.fulfill(status=200, content_type="image/png", body=PNG)
            else:
                route.fulfill(
                    content_type="text/html",
                    body='<img src="' + URL + '"><a href="' + URL + '?click">Open</a>',
                )

        context.route("**/*", serve)
        with capture_files(page) as captured:
            page.goto("https://freelancehunt.com/test")
            page.wait_for_timeout(300)
            first = read_loaded_file(captured, URL, max_bytes=1024)
            second = obtain_file(page, captured, {"url": URL}, max_bytes=1024)
            assert first["body"] == second["body"] == PNG
            assert counts[URL] == 1
            assert read_loaded_file(captured, URL + "?absent", max_bytes=1024) is None
            clicked = obtain_file(page, captured, {"url": URL + "?click"}, max_bytes=1024)
            assert clicked["body"] == PNG and counts[URL + "?click"] == 1
            page.goto("https://freelancehunt.com/test")
            page.evaluate(
                """url => {
                const a = document.createElement('a');
                a.href = url; a.className = 'photoswipe'; a.textContent = 'Gallery';
                a.onclick = event => {
                    event.preventDefault();
                    const d = document.createElement('div');
                    d.className = 'pswp pswp--open';
                    setTimeout(() => d.classList.add('pswp--ui-visible'), 250);
                    const image = document.createElement('img'); image.src = url; d.append(image);
                    const close = document.createElement('button');
                    close.className = 'pswp__button--close'; close.textContent = 'Close';
                    close.onclick = () => {if(d.classList.contains('pswp--ui-visible')) d.remove();}; d.append(close);
                    document.body.append(d);
                };
                document.body.append(a);
            }""",
                URL + "?gallery",
            )
            assert (
                obtain_file(page, captured, {"url": URL + "?gallery"}, max_bytes=1024)["body"]
                == PNG
            )
            assert page.locator(".pswp--open").count() == 0
            assert counts[URL + "?gallery"] == 1
            before = dict(counts)
            raw = inspect_page(
                page, prepare=lambda tab, *args: tab.evaluate("document.body.dataset.spec = 'done'")
            )
            assert 'data-spec="done"' in raw["html"] and counts == before
            page.evaluate("""() => {
                const bid = document.createElement('article'); bid.id = 'bid-123';
                const example = document.createElement('div');
                example.dataset.action = 'view-snippet'; example.dataset.snippetId = '456';
                example.textContent = 'Work example';
                example.onclick = () => fetch('/ua/showcase/data/456').catch(()=>{});
                bid.append(example); document.body.append(bid);
            }""")
            try:
                obtain_file(
                    page,
                    captured,
                    {"url": URL + "?original", "source_bid_id": 123, "source_work_id": 456},
                    max_bytes=1024,
                )
            except IncompleteFile as error:
                assert error.details["challenge_detected"]
                assert error.details["ui_responses"][0]["status"] == 403
            else:
                raise AssertionError("Blocked work dialog was not reported")
            page.goto(URL + "?partial")
            try:
                read_loaded_file(captured, URL + "?partial", max_bytes=1024)
            except ValueError:
                pass
            else:
                raise AssertionError("Partial video accepted as complete")
        assert captured == {}
        browser.close()
    print(
        "PASS: raw-only shot interface; one image request despite two reads; click acquisition and gallery closure; absent file and partial media; listener cleanup"
    )


if __name__ == "__main__":
    check_spec()
