import sys
from pathlib import Path

from types import SimpleNamespace
from urllib.parse import urlsplit, parse_qs
from unittest.mock import patch
from fl_curiosity.freelancehunt.internals.pool import make_fetch, shots, category_pages
from fl_curiosity.freelancehunt.legacy.collect_projects import collect_projects


def check_interface():
    def opener(label):
        def open_page(url):
            raise AssertionError("Unexpected network")

        open_page.page = SimpleNamespace(label=label)
        return open_page

    calls = []

    def fetch_page(url, *, open_page, **options):
        calls.append((open_page.page.label, url))
        return {
            "url": url,
            "html": '<h1>Projects</h1><article class="project-card"><a class="project-link" href="/project/test/123.html">Test</a><a class="project-skill" href="/ua/projects/skill/ai/192.html">AI</a></article>',
            "session": open_page.page.label,
        }

    with (
        patch("fl_curiosity.freelancehunt.internals.pool.fetch_page", side_effect=fetch_page),
        patch("fl_curiosity.freelancehunt.internals.pool.inspect_page") as inspect,
    ):
        first = make_fetch(opener("first"), pause=lambda _: None)
        second = make_fetch(opener("second"), pause=lambda _: None)
        try:
            first.paginate("https://freelancehunt.com/projects?page=2")
        except RuntimeError:
            pass
        else:
            raise AssertionError("Pagination before opening accepted")
        assert collect_projects(192, fetch=first) == [
            {"url": "https://freelancehunt.com/project/test/123.html", "category_ids": [192]}
        ]
        collect_projects(192, fetch=first, page_number=2)
        saved = first.current()
        second("https://freelancehunt.com/project/other/456.html")
        assert first.current() is saved
        assert second.current()["session"] == "second"
        assert [x[0] for x in calls] == ["first", "first", "second"]
        inspect.return_value = {"url": saved["url"], "html": "after action"}

        def action(*args):
            pass

        assert first.spec(action)["html"] == "after action"
        assert inspect.call_args.args[0].label == "first"
        assert inspect.call_args.kwargs["prepare"] is action
        assert first.current()["html"] == "after action"
        try:
            first.file({"url": "unused"}, 1024)
        except RuntimeError:
            pass
        else:
            raise AssertionError("File operation without capture accepted")
    print(
        "PASS: pagination, isolated closure state, current raw, spec dispatch, file capture boundary"
    )


def check_categories():
    calls = []
    current = {}

    def fetch(url, **options):
        nonlocal current
        query = parse_qs(urlsplit(url).query)
        assert query["skills[]"] == ["192", "113"]
        page = int(query["page"][0])
        calls.append(page)
        ids = (1, 2) if page == 1 else (2, 3)
        html = "<h1>Projects</h1>" + "".join(
            f'<article class="project-card"><a class="project-link" href="/project/test/{i}.html">P</a><a class="project-skill" href="/ua/projects/skill/ai/{192 if page==1 else 113}.html">AI</a></article>'
            for i in ids
        )
        html += '<nav class="pagination"><a href="?skills%5B%5D=113&amp;skills%5B%5D=192&amp;page=2">2</a><a href="?skills%5B%5D=192&amp;page=99">other</a></nav>'
        current = {"url": url, "html": html}
        return current

    fetch.paginate = fetch
    fetch.current = lambda: current
    assert len(collect_projects([192, 113, 192], fetch=fetch)) == 2
    assert calls == [1]
    calls.clear()
    result = shots([192, 113, 192], open_page=SimpleNamespace(), fetch=fetch, log=lambda _: None)
    assert calls == [1, 2] and [item["url"].rsplit("/", 1)[-1] for item in result] == [
        "1.html",
        "2.html",
        "3.html",
    ]
    assert result[1]["category_ids"] == [192, 113]
    calls.clear()
    with patch(
        "fl_curiosity.freelancehunt.internals.pool.category_pages",
        side_effect=AssertionError("Pagination must not be inspected"),
    ):
        first = shots(
            [192, 113],
            open_page=SimpleNamespace(),
            fetch=fetch,
            log=lambda _: None,
            first_page_only=True,
        )
    assert calls == [1]
    assert [item["url"].rsplit("/", 1)[-1] for item in first] == ["1.html", "2.html"]
    assert all(item["category_ids"] == [192] for item in first)
    calls.clear()
    again = shots(
        [192, 113],
        open_page=SimpleNamespace(),
        fetch=fetch,
        log=lambda _: None,
        first_page_only=True,
    )
    assert calls == [1] and again == first

    assert category_pages(
        '<a rel="next" href="?skills%5B0%5D=192&amp;skills%5B1%5D=113&amp;page=3">3</a>',
        current["url"],
        [192, 113],
    ) == [3]
    before = list(calls)
    assert (
        collect_projects([], fetch=fetch) == []
        and shots([], open_page=SimpleNamespace(), fetch=fetch) == []
    )
    for invalid in ([192, "113"], [192, True], [192, 0], [192, -1], [192, None], True):
        for handler in (
            lambda: collect_projects(invalid, fetch=fetch),
            lambda: shots(invalid, open_page=SimpleNamespace(), fetch=fetch),
        ):
            try:
                handler()
            except ValueError:
                pass
            else:
                raise AssertionError("Invalid categories accepted")
    assert calls == before
    with patch(
        "fl_curiosity.freelancehunt.internals.pool.shot_project", return_value={"project_id": 1}
    ) as shot:
        assert shots(
            ["https://freelancehunt.com/project/test/1.html"],
            open_page=SimpleNamespace(),
            fetch=fetch,
        ) == [{"project_id": 1}]
        assert shot.call_count == 1
        items = [
            {"url": "https://freelancehunt.com/project/test/1.html", "category_ids": [192, 113]}
        ]
        assert shots(items, open_page=SimpleNamespace(), fetch=fetch) == [
            {"project_id": 1, "category_ids": [192, 113]}
        ]
        assert shot.call_count == 2
    assert category_pages(
        '<a rel="next" href="?skills%5B%5D=192&page=2">next</a>',
        "https://freelancehunt.com/ua/projects?skills%5B%5D=192",
        192,
    ) == [2]
    print(
        "PASS: multiple categories, deduplication, combined pagination, foreign-filter rejection, input validation before network, URL-list compatibility"
    )


if __name__ == "__main__":
    check_interface()
    check_categories()
