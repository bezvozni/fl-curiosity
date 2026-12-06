"""HTTP shot workers: category ID -> project links -> project data, and entity shots.

Each worker owns one HttpFetch (its last page for pagination); every request goes through
the site adapter freelancehunt/fetch.py, so a worker holds no session, lease or proxy.
"""

import re
import sys
import time
from contextlib import contextmanager
from queue import Empty, Queue
from threading import Event, Thread
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup

from ... import telemetry
from ..kinds import BY_KIND
from ..legacy.collect_projects import category_ids, collect_projects
from ..kinds.project import shot_project
from ..urls import project_url
from .files import download_files
from .http import HttpFetch

MAX_WORKERS = 256


@telemetry.worker("шоты")
def shots(
    target,
    *,
    fetch,
    kind=None,
    on_result=None,
    on_error=None,
    on_raw=None,
    log=print,
    first_page_only=False,
):
    """Sequential walk; the handlers let the caller save every result at once."""
    if type(first_page_only) is not bool:
        raise ValueError("first_page_only must be boolean")
    entity = BY_KIND.get(kind)
    if entity is not None and kind != "project" and not entity.media:
        data = entity.shot(target, fetch=fetch, on_raw=on_raw)
        if on_result:
            on_result(data)
        return data

    if kind is not None:
        if entity is None or not entity.media:
            raise ValueError("Unknown file shot")
        data = entity.shot(target, fetch=fetch, on_raw=on_raw)
        data = download_files(data, read_file=fetch.file)
        data["files"] = list({item["url"]: item for item in data["files"]}.values())
        data["complete"] = data["complete"] and all(
            item["status"] == "downloaded" for item in data["downloads"]
        )
        if on_result:
            on_result(data)
        return data

    project_categories = {}
    if isinstance(target, list) and target and all(isinstance(item, dict) for item in target):
        for item in target:
            project_url(item["url"])
            values = item.get("category_ids")
            if not isinstance(values, list) or not values:
                raise ValueError("Project must have category_ids")
            project_categories[item["url"]] = list(
                dict.fromkeys(project_categories.get(item["url"], []) + category_ids(values))
            )
        target = list(project_categories)

    if isinstance(target, bool):
        raise ValueError("Expected category ID or list of projects")
    if type(target) is int or (
        isinstance(target, list) and target and not all(isinstance(item, str) for item in target)
    ):
        target = category_ids(target)
        pending, visited, signatures, projects = {1}, set(), set(), {}
        while pending:
            number = min(pending)
            pending.remove(number)
            log(f"Category {target}, page {number}")
            links = collect_projects(target, page_number=number, fetch=fetch)
            signature = tuple(sorted(project_url(item["url"])[1] for item in links))
            if signature and signature in signatures:
                raise RuntimeError("Pagination repeated a previously collected page")
            signatures.add(signature)
            visited.add(number)
            for item in links:
                project = projects.setdefault(
                    project_url(item["url"])[1], {**item, "category_ids": []}
                )
                project["category_ids"] = list(
                    dict.fromkeys(project["category_ids"] + item["category_ids"])
                )
            if not first_page_only:
                raw = fetch.current()
                for last_page in category_pages(raw["html"], raw["url"], target):
                    pending.update(set(range(1, last_page + 1)) - visited)
            log(f"Collected {len(projects)} unique project links")
        return list(projects.values())
    if not isinstance(target, list):
        raise ValueError("Expected category ID or list of project URLs")
    for project in target:
        project_url(project)  # Проверка всего списка до первого перехода.
    results = []
    for index, project in enumerate(target, 1):
        log(f"Project {index}/{len(target)}")
        try:
            data = shot_project(project, fetch=fetch, on_raw=on_raw)
            if project in project_categories:
                data["category_ids"] = project_categories[project]
        except Exception as error:
            if on_error is None:
                raise
            on_error(project, error)
            continue
        if on_result:
            on_result(data)
        results.append(data)
    return results


@contextmanager
def shot_session(**options):
    """One HTTP worker: collect(target, kind=...) over its own HttpFetch."""
    fetch = HttpFetch(**options)
    log = lambda message: print(message, file=sys.stderr, flush=True)

    def collect(
        target, *, kind=None, on_result=None, on_error=None, on_raw=None, first_page_only=False
    ):
        return shots(
            target,
            fetch=fetch,
            kind=kind,
            on_result=on_result,
            on_error=on_error,
            on_raw=on_raw,
            log=log,
            first_page_only=first_page_only,
        )

    yield collect


def category_pages(html, url, category_id):
    categories = set(category_ids(category_id))
    pages = set()
    soup = BeautifulSoup(html, "html.parser")
    for link in soup.select('.pagination a[href], a[rel="next"], a[rel="last"]'):
        target = urlsplit(urljoin(url, link["href"]))
        query = parse_qs(target.query)
        selected = [
            value
            for key, values in query.items()
            if key == "skills[]" or re.fullmatch(r"skills\[\d+\]", key)
            for value in values
        ]
        same_category = (
            bool(selected)
            and all(value.isdigit() for value in selected)
            and {int(value) for value in selected} == categories
        )
        if len(categories) == 1 and not selected:
            same_category = target.path.rstrip("/").endswith(f"/{next(iter(categories))}.html")
        if (
            target.scheme != "https"
            or target.hostname != "freelancehunt.com"
            or "/projects" not in target.path
            or not same_category
        ):
            continue
        number = query.get("page", ["1"])[0]
        if number.isdigit() and int(number) > 0:
            pages.add(int(number))
    return sorted(pages)


@contextmanager
def shot_pool(*, workers=8, on_raw=None, on_failure=None, on_tick=None):
    """Stream bounded jobs over `workers` threads, each with its own shot_session."""
    if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
        raise ValueError("Expected 1 to 256 workers")
    if on_raw is not None and not callable(on_raw):
        raise TypeError("Expected a callable raw-shot observer")
    for callback in (on_failure, on_tick):
        if callback is not None and not callable(callback):
            raise TypeError("Expected callable pool callbacks")
    profile_ids = tuple(range(workers))
    queues = [Queue(maxsize=1) for _ in profile_ids]
    results = Queue()
    stop = Event()
    parent = telemetry.CURRENT.get()

    def worker(number, jobs):
        with telemetry.parallel_worker(parent, f"freelancehunt:{number}"):
            with shot_session() as collect:
                while True:
                    job = jobs.get()
                    if job is None:
                        break
                    if stop.is_set():
                        continue
                    event = {"profile_id": number, "job": job}
                    try:
                        kind = job["kind"]
                        options = {"on_raw": lambda raw: on_raw(number, job, raw)} if on_raw else {}
                        if kind == "projects":
                            data = collect(job["target"], first_page_only=True, **options)
                        elif kind == "project":
                            data = collect([job["target"]], **options)[0]
                        else:
                            data = collect(job["target"], kind=kind, **options)
                        results.put({**event, "data": data})
                    except Exception as error:
                        failure = {}
                        if on_failure is not None:
                            try:
                                failure["failure"] = on_failure(number, job, error)
                            except Exception as observer_error:
                                failure["failure_observer_error"] = type(observer_error).__name__
                        results.put(
                            {
                                **event,
                                "error": type(error).__name__,
                                "message": type(error).__name__,
                                **failure,
                            }
                        )

    threads = [
        Thread(
            target=worker,
            args=(number, jobs),
            name=f"shot-profile-{number}",
        )
        for number, jobs in zip(profile_ids, queues)
    ]
    cursor = 0
    streams = set()
    batch_active = False

    def run(jobs):
        def iterate():
            nonlocal cursor, batch_active
            if batch_active:
                raise RuntimeError("Another shot batch is still being consumed")
            batch_active = True
            streams.add(stream)
            pending = 0
            try:
                source = iter(jobs)
                exhausted = False
                ready = [(cursor + offset) % len(queues) for offset in range(len(queues))]
                slots = {number: slot for slot, number in enumerate(profile_ids)}
                while pending or not exhausted:
                    if on_tick is not None:
                        on_tick()
                    while not exhausted and ready:
                        try:
                            job = next(source)
                        except StopIteration:
                            exhausted = True
                            break
                        # A durable scheduler may have no ready job yet. Keep free
                        # workers available while accepted jobs discover dependencies.
                        if job is None and on_tick is not None:
                            break
                        slot = ready.pop(0)
                        if threads[slot].ident is None:
                            threads[slot].start()
                        queues[slot].put(job)
                        cursor = (slot + 1) % len(queues)
                        pending += 1
                    if pending:
                        try:
                            event = results.get(timeout=0.2 if on_tick is not None else None)
                        except Empty:
                            continue
                        pending -= 1
                        ready.append(slots[event["profile_id"]])
                        yield event  # Результаты сохраняет вызывающий поток; браузер остаётся у своего работника.
                    elif not exhausted and on_tick is not None:
                        time.sleep(0.2)
            finally:
                # Closing a partially consumed batch must not mix old results into its successor.
                for _ in range(pending):
                    results.get()
                batch_active = False
                streams.discard(stream)

        stream = iterate()
        return stream

    try:
        yield run  # Замыкание сохраняет очереди и номер следующего профиля между этапами и кругами.
    finally:
        for stream in list(streams):
            stream.close()
        stop.set()
        for jobs in queues:
            jobs.put(None)
        for thread in threads:
            if thread.ident is not None:
                thread.join()
