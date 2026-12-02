"""ID категории → ссылки всех проектов; список ссылок → данные проектов."""

import re
import random
import time
import sys
from queue import Queue, Empty
from threading import Thread, Event
from contextlib import contextmanager, nullcontext
from pathlib import Path
from urllib.parse import urljoin, urlsplit, parse_qs
from bs4 import BeautifulSoup
from .. import telemetry
from .profiles import select_profile, worker_ids
from .shot_project import shot_project, project_url
from .collect_projects import collect_projects, category_ids
from .shot_employer import shot_employer
from .shot_freelancer import shot_freelancer
from .shot_showcase import shot_showcase
from .shot_spec.download_files import download_files


# Historical browser helpers load only for an explicitly supplied browser page.
def fetch_page(*args, **options):
    from .browser import fetch_page as capture

    return capture(*args, **options)


def capture_files(*args, **options):
    from .browser import capture_files as capture

    return capture(*args, **options)


def inspect_page(*args, **options):
    from .browser import inspect_page as capture

    return capture(*args, **options)


def obtain_file(*args, **options):
    from .shot_spec.files import obtain_file as capture

    return capture(*args, **options)


@telemetry.worker("шоты")
def shots(
    target,
    *,
    open_page,
    kind=None,
    on_result=None,
    on_error=None,
    on_raw=None,
    pause=time.sleep,
    log=print,
    fetch=None,
    first_page_only=False,
):
    """Последовательный обход; обработчики позволяют main сразу сохранять каждый результат."""
    if type(first_page_only) is not bool:
        raise ValueError("first_page_only must be boolean")
    provided_fetch = fetch
    fetch = fetch or make_fetch(open_page, pause=pause, log=log)

    if kind in ("employer", "freelancer"):
        handler = shot_employer if kind == "employer" else shot_freelancer
        data = handler(target, fetch=fetch, on_raw=on_raw)
        if on_result:
            on_result(data)
        return data

    if kind is not None:
        with nullcontext() if provided_fetch else capture_files(open_page.page) as captured:
            fetch = provided_fetch or make_fetch(open_page, pause=pause, log=log, captured=captured)
            handlers = {"showcase": shot_showcase}
            if kind not in handlers:
                raise ValueError("Unknown file shot")
            read_file = fetch.file
            data = handlers[kind](target, fetch=fetch, on_raw=on_raw)
            data = download_files(data, read_file=read_file)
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
            if hasattr(open_page, "verified"):
                open_page.verified(True)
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
            with nullcontext() if provided_fetch else capture_files(open_page.page) as captured:
                project_fetch = provided_fetch or make_fetch(
                    open_page, pause=pause, log=log, captured=captured
                )
                data = shot_project(project, fetch=project_fetch, on_raw=on_raw)
            if project in project_categories:
                data["category_ids"] = project_categories[project]
        except Exception as error:
            if hasattr(open_page, "verified"):
                open_page.verified(False)
            if on_error is None:
                raise
            on_error(project, error)
            continue
        if hasattr(open_page, "verified"):
            open_page.verified(True)
        if on_result:
            on_result(data)
        results.append(data)
    return results


def make_fetch(open_page, *, pause=time.sleep, log=print, captured=None, reuse=False):
    # ЗАМЫКАНИЕ НА ЖИВОМ ПРИМЕРЕ.
    # shots вызывает make_fetch для конкретной сессии и получает функцию fetch.
    # В аргументах fetch(url) нет браузера. Но внутри используется paced_open,
    # а paced_open обращается к open_page, pause и log ЭТОГО вызова make_fetch.
    # Python сохраняет доступ к этим внешним переменным — это и есть замыкание.
    # Сохраняется связь с объектами, не копия браузера и не новый браузер на каждый вызов.
    latest = None

    def paced_open(url):
        delay = random.uniform(4, 8)
        log(f"Pause {delay:.1f}s before navigation")
        started = time.monotonic()
        pause(delay)
        if hasattr(open_page, "telemetry"):
            open_page.telemetry.emit(
                "navigation_pause", {"planned_s": delay, "actual_s": time.monotonic() - started}
            )
        return open_page(url)

    paced_open.page = open_page.page
    if hasattr(open_page, "telemetry"):
        paced_open.telemetry = open_page.telemetry

    def fetch(url, **options):
        # Этот код выполняется позднее: когда шот вызовет переданную функцию.
        # make_fetch к этому времени уже вернула результат, но её переменные доступны.
        nonlocal latest  # Меняем общую ячейку внешней функции, а не создаём локальную latest.

        def identity(address):
            parsed = urlsplit(address)
            path = parsed.path
            for prefix in ("/ua/", "/ru/", "/en/"):
                if path.startswith(prefix):
                    path = path[len(prefix) - 1 :]
                    break
            return parsed.netloc, path, parsed.query

        if (
            reuse
            and latest is not None
            and not options.get("prepare")
            and identity(url) == identity(latest["url"])
            and identity(getattr(open_page.page, "url", "")) == identity(latest["url"])
        ):
            return latest  # Ставки одного проекта используют уже полученный raw без повторного перехода.
        if captured is not None:
            for key in ("responses", "downloads", "ui_responses", "media"):
                captured[key].clear()
            captured["media_bytes"] = 0
        latest = fetch_page(url, open_page=paced_open, **options)
        return latest

    def paginate(url, **options):
        # Решение о переключении принимает шот; пауза, переход и сбор raw остаются здесь.
        # Это обычный переход на URL страницы выдачи, не имитация клика по кнопке.
        # Та же fetch означает тот же браузер и обновление той же latest.
        if latest is None:
            raise RuntimeError("Open the first page before pagination")
        return fetch(url, **options)

    def current():
        # Возвращаем последний raw, уже полученный этим интерфейсом; сетевого запроса нет.
        if latest is None:
            raise RuntimeError("No page has been fetched")
        return latest

    def spec(action, *, ready="body", **options):
        # Специальный сценарий выполняется на текущей странице под подпиской browser.py.
        # Шот передаёт функцию сценария; Page получит только эта функция из shot_spec.
        nonlocal latest
        if latest is None:
            raise RuntimeError("Open a page before running a scenario")
        latest = inspect_page(open_page.page, prepare=action, ready=ready, **options)
        return latest

    def file(asset, limit):
        # captured — подписка текущего файлового обхода. Она тоже взята из внешней области.
        # Самому шоту ни вкладка, ни хранилище ответов не передаются.
        if captured is None or "responses" not in captured:
            raise RuntimeError("File capture is not active")
        return obtain_file(open_page.page, captured, asset, max_bytes=limit)

    # Функция в Python — объект: ей можно назначить атрибуты с другими функциями.
    # fetch.paginate — именно такой атрибут; это НЕ автоматический эффект замыкания.
    # Замыкание даёт доступ к окружению, а следующие присваивания делают операции доступными шоту.
    fetch.paginate = paginate
    fetch.current = current
    fetch.spec = spec
    fetch.file = file
    if hasattr(open_page, "telemetry"):
        fetch.telemetry = open_page.telemetry
    # Передаём объект функции БЕЗ скобок. return fetch(...) означало бы выполнить её сейчас.
    # Пример: collect_projects(192, fetch=fetch) получает функцию, а внутри fetch(url) вызывает её.
    # Следующая страница: fetch.paginate(next_url). Оба вызова используют одну сессию.
    # Второй вызов make_fetch создаст ДРУГОЕ окружение и отдельную latest.
    # Сложность чтения: место создания функции и место её вызова находятся в разных файлах.
    # Проследить связь можно так: shots → make_fetch → аргумент fetch шота → вызов fetch(url).
    # Замыкание не продлевает жизнь открытого браузера: работать нужно внутри with shot_session().
    return fetch


@contextmanager
def shot_session(*, profile_id=None, headless=False, provider="auto", transport=None):
    """One HTTP worker; legacy profile/headless arguments do not launch Chrome."""
    from .http import fetch_session

    select_profile(profile_id=profile_id)
    log = lambda message: print(message, file=sys.stderr, flush=True)
    with fetch_session(transport=transport, provider=provider) as fetch:

        def collect(
            target, *, kind=None, on_result=None, on_error=None, on_raw=None, first_page_only=False
        ):
            return shots(
                target,
                open_page=None,
                kind=kind,
                on_result=on_result,
                on_error=on_error,
                on_raw=on_raw,
                log=log,
                fetch=fetch,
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


def parallel_shots(projects, *, profile_ids=None, workers=None, providers=None):
    profile_ids = worker_ids(profile_ids, workers)
    unique = {}
    for project in projects:
        item = {"url": project} if isinstance(project, str) else dict(project)
        _, identity = project_url(item["url"])
        if "category_ids" in item:
            item["category_ids"] = category_ids(item["category_ids"])
        if identity in unique:
            previous = unique[identity]
            previous["category_ids"] = list(
                dict.fromkeys(previous.get("category_ids", []) + item.get("category_ids", []))
            )
        else:
            unique[identity] = item
    if not unique:
        return
    for number in profile_ids:
        select_profile(Path(__file__).resolve().parents[2], number)
    jobs = [
        {
            "kind": "project",
            "target": item if item.get("category_ids") else item["url"],
            "url": item["url"],
        }
        for item in unique.values()
    ]
    # The common pool closes an expired lease before another job obtains a new one.
    with shot_pool(profile_ids=profile_ids, providers=providers) as run:
        for event in run(jobs):
            yield {key: value for key, value in event.items() if key != "job"} | {
                "url": event["job"]["url"]
            }


def available_profiles(profile_ids):
    ready, unavailable = [], []
    for number in profile_ids:
        try:
            select_profile(Path(__file__).resolve().parents[2], number)
            ready.append(number)
        except ValueError as error:
            unavailable.append({"profile_id": number, "error": str(error)})
    return ready, unavailable


@contextmanager
def shot_pool(
    *,
    profile_ids=None,
    workers=None,
    providers=None,
    headless=False,
    on_raw=None,
    transport_factory=None,
    on_failure=None,
    recycle_on_error=False,
    on_tick=None,
):
    """Stream bounded jobs; each worker owns its HTTP session and lease."""
    profile_ids = worker_ids(profile_ids, workers)
    if providers is not None:
        if isinstance(providers, str):
            raise ValueError("Expected one distinct provider ID per worker")
        providers = tuple(providers)
        if (
            len(providers) != len(profile_ids)
            or any(not isinstance(p, str) or not p.strip() for p in providers)
            or len(set(providers)) != len(providers)
        ):
            raise ValueError("Expected one distinct provider ID per worker")
    if on_raw is not None and not callable(on_raw):
        raise TypeError("Expected a callable raw-shot observer")
    for callback in (transport_factory, on_failure, on_tick):
        if callback is not None and not callable(callback):
            raise TypeError("Expected callable pool callbacks")
    if type(recycle_on_error) is not bool:
        raise ValueError("Expected a boolean recycle_on_error")
    for number in profile_ids:
        select_profile(Path(__file__).resolve().parents[2], number)
    queues = [Queue(maxsize=1) for _ in profile_ids]
    results = Queue()
    stop = Event()
    parent = telemetry.CURRENT.get()
    close_errors = []

    def worker(number, jobs, provider):
        with telemetry.parallel_worker(parent, f"freelancehunt:{number}"):
            session = collect = None
            try:
                while True:
                    job = jobs.get()
                    if job is None:
                        break
                    if stop.is_set():
                        continue
                    event = {"profile_id": number, "job": job}
                    try:
                        if session is None:
                            options = {"headless": headless} if headless else {}
                            if provider is not None:
                                options["provider"] = provider
                            if transport_factory is not None:
                                options["transport"] = transport_factory(number, provider)
                            opening = shot_session(profile_id=number, **options)
                            collect = opening.__enter__()
                            session = opening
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
                        cleanup = {}
                        if (
                            recycle_on_error or str(error) == "hub_lease_expired"
                        ) and session is not None:
                            expired = session
                            session = collect = None
                            try:
                                expired.__exit__(None, None, None)
                            except Exception as closing_error:
                                cleanup["cleanup_error"] = type(closing_error).__name__
                        # Network exception text can include proxy credentials.
                        message = (
                            str(error)
                            if str(error) in ("hub_lease_expired", "http_session_lease_changed")
                            else type(error).__name__
                        )
                        if on_failure is not None:
                            try:
                                cleanup["failure"] = on_failure(number, job, error)
                            except Exception as observer_error:
                                cleanup["failure_observer_error"] = type(observer_error).__name__
                        results.put(
                            {**event, "error": type(error).__name__, "message": message, **cleanup}
                        )
            finally:
                if session is not None:
                    try:
                        session.__exit__(None, None, None)
                    except Exception as error:
                        close_errors.append(type(error).__name__)

    threads = [
        Thread(
            target=worker,
            args=(number, jobs, providers[i] if providers else None),
            name=f"shot-profile-{number}",
        )
        for i, (number, jobs) in enumerate(zip(profile_ids, queues))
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
        if close_errors:
            raise RuntimeError("worker_session_cleanup_failed")
