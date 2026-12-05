"""Браузерная загрузка: подписка, ожидание и сырые тела ответов без разбора данных сайта."""

import base64
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from ...files import IncompleteFile


@contextmanager
def browser_session(
    *, root=None, profile_id=None, log=print, headless=True, provider="auto", hub=None
):
    """One project-owned Chrome profile bound to one expiring Hub lease."""
    from .profiles import select_profile
    from ...gateway import GatewayClient, extra_domains_for_site
    from ...model import BlockedError
    from ...network import proxy_options
    from ...transport import HubTransport
    from playwright.sync_api import sync_playwright

    slot = select_profile(profile_id=profile_id)
    slot["path"].parent.mkdir(parents=True, exist_ok=True)
    client = hub or GatewayClient()
    domains = (
        "freelancehunt.com",
        "content.freelancehunt.com",
        "fonts.googleapis.com",
        "fonts.gstatic.com",
        "youtube.com",
        "youtu.be",
        "googlevideo.com",
        "ytimg.com",
    )
    if hasattr(client, "create_session"):
        session = client.create_session(
            "freelancehunt",
            ttl_seconds=3600,
            domains=extra_domains_for_site("freelancehunt", domains),
        )
        route = {
            "lease_id": session["session_id"],
            "local_proxy_url": session["proxy_url"],
            "expires_at": session["expires_at"],
        }
    else:
        route = client.acquire(provider=provider, ttl_seconds=3600, allowed_domains=domains)
    try:
        with sync_playwright() as playwright:
            try:
                context = playwright.chromium.launch_persistent_context(
                    str(slot["path"]),
                    channel="chrome",
                    headless=headless,
                    proxy=proxy_options(route),
                    locale="uk-UA",
                    service_workers="block",
                    args=[
                        "--disable-quic",
                        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                    ],
                )
            except Exception:
                raise RuntimeError("browser_start_failed") from None
            try:

                def permitted(request):
                    address = urlsplit(request.url)
                    return time.time() + 10 < route["expires_at"] and (
                        address.scheme in ("data", "blob", "about")
                        or address.scheme == "https"
                        and any(
                            address.hostname == host
                            or (address.hostname or "").endswith("." + host)
                            for host in domains
                        )
                    )

                context.route(
                    "**/*", lambda r: r.continue_() if permitted(r.request) else r.abort()
                )
                page = context.pages[0] if context.pages else context.new_page()
                page.file_proxy = proxy_options(route)

                def open_page(url):
                    address = urlsplit(url)
                    if address.scheme != "https" or address.hostname != "freelancehunt.com":
                        raise ValueError("invalid_freelancehunt_navigation")
                    if time.time() + 60 >= route["expires_at"]:
                        raise RuntimeError("hub_lease_expired")
                    try:
                        response = page.goto(url, wait_until="domcontentloaded", timeout=60000)
                    except Exception:
                        raise RuntimeError("browser_navigation_failed") from None
                    if HubTransport._challenge(
                        page.content().encode(), response.headers if response else {}
                    ):
                        raise BlockedError("freelancehunt_browser_challenge")
                    if response is None or response.status != 200:
                        raise RuntimeError("browser_document_not_available")
                    return page

                open_page.page = page
                yield open_page
            finally:
                context.close()
    finally:
        if hasattr(client, "close_session"):
            client.close_session(route["lease_id"])
        else:
            client.release(route["lease_id"])


def fetch_page(url, *, open_page, ready, select_request=None, prepare=None):
    # open_page — переданная функция нашей сессии, а не метод Playwright.
    # Путь передачи: browser_session → shot_session → shots → шот → fetch_page.
    # shots оборачивает её в paced_open для паузы, сохраняя атрибут .page.
    page = open_page.page  # Уже открытая вкладка: подписываемся на ответы до перехода.
    responses, issues, pending = [], [], set()
    document_statuses = []
    last_activity = time.monotonic()

    def relevant(request):
        return request.resource_type in ("xhr", "fetch") and (
            select_request is None or select_request(request)
        )

    def started(request):
        nonlocal last_activity
        if relevant(request):
            pending.add(request)
            last_activity = time.monotonic()

    def finished(request):
        nonlocal last_activity
        if request in pending:
            pending.discard(request)
            last_activity = time.monotonic()

    def failed(request):
        if relevant(request):
            issues.append({"network_error": urlsplit(request.url).path})
        finished(request)

    def received(response):
        if response.request.resource_type == "document" and response.frame == page.main_frame:
            document_statuses.append(response.status)
        if not relevant(response.request):
            return
        try:
            responses.append(
                {
                    "url": response.url,
                    "status": response.status,
                    "content_type": response.headers.get("content-type", ""),
                    "body": response.text(),
                }
            )
        except Exception as error:
            issues.append({"response_error": type(error).__name__})

    listeners = [
        ("request", started),
        ("requestfinished", finished),
        ("requestfailed", failed),
        ("response", received),
    ]
    for event, callback in listeners:
        page.on(event, callback)
    try:
        page = open_page(
            url
        )  # Вызов замыкания: внутри navigate обрабатывает CAPTCHA; возвращается та же вкладка.
        deadline = time.monotonic() + 45
        try:
            page.locator(ready).first.wait_for(state="attached", timeout=10000)
        except Exception as error:
            issues.append({"readiness": type(error).__name__})

        def settle():
            start = time.monotonic()
            while time.monotonic() < deadline:
                page.wait_for_timeout(200)
                now = time.monotonic()
                if not pending and now - last_activity >= 1 and now - start >= 2:
                    return
            if "load_timeout" not in issues:
                issues.append("load_timeout")

        settle()
        interaction = (
            prepare(page, responses, issues, settle, deadline) if prepare is not None else None
        )
        smooth_scroll(page, deadline=deadline)
        settle()
        html = page.content()
        return {
            "requested_url": url,
            "url": page.url,
            "html": html,
            "responses": responses,
            "interaction": interaction,
            "document_statuses": document_statuses,
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "load": {
                "complete": not issues and not pending,
                "issues": issues,
                "pending_requests": len(pending),
            },
        }
    finally:
        for event, callback in listeners:
            page.remove_listener(event, callback)


def smooth_scroll(page, *, deadline=None, speed=650, max_seconds=15):
    # Прокрутка: скорость в пикселях/секунду, deadline — time.monotonic().
    if speed <= 0:
        raise ValueError("Scroll speed must be positive")
    remaining = (
        max_seconds
        if deadline is None
        else min(max_seconds, max(0, deadline - time.monotonic() - 1))
    )
    if remaining <= 0 or page.is_closed():
        return {"complete": False, "reason": "no_time"}
    telemetry = getattr(page, "captcha_telemetry", None)
    started = time.monotonic()
    if telemetry:
        telemetry.emit(
            "scroll_started",
            {
                "budget_s": remaining,
                "base_speed_px_s": speed,
                "deadline_known": deadline is not None,
                "geometry": page.evaluate(
                    "({y:scrollY,height:document.scrollingElement?.scrollHeight,viewport:innerHeight})"
                ),
            },
        )
    result = page.evaluate(
        """async ({seconds, speed}) => {
        const root = document.scrollingElement;
        if (window.__fhScrollResult) return {...window.__fhScrollResult, reason: 'already_scrolled'};
        if (!root || root.scrollHeight <= root.clientHeight) return {complete: true, reason: 'no_scroll_area'};
        const start = performance.now(), end = start + seconds * 1000;
        const stopAt = end + root.scrollTop/(speed/2)*1000 + 2000;
        let last = start, stable = 0, previousHeight = root.scrollHeight;
        let direction = 1, reachedBottom = false;
        const savedStyles = ['scroll-behavior', 'scroll-snap-type', 'overflow-anchor'].map(key =>
            [key, root.style.getPropertyValue(key), root.style.getPropertyPriority(key)]);
        root.style.setProperty('scroll-behavior', 'auto', 'important');
        root.style.setProperty('scroll-snap-type', 'none', 'important');
        root.style.setProperty('overflow-anchor', 'none', 'important');
        try {
            while (performance.now() < stopAt) {
                await new Promise(resolve => setTimeout(resolve, 16));
                const now = performance.now(), elapsed = Math.min(0.05, (now-last)/1000);
                const bottom = root.scrollHeight-root.clientHeight-root.scrollTop <= 2;
                if (direction === 1) {
                    reachedBottom = reachedBottom || bottom;
                    stable = bottom && previousHeight === root.scrollHeight ? stable+(now-last) : 0;
                    const returnSeconds = root.scrollTop / (speed/2);
                    if (stable >= 400 || (end-now)/1000 <= returnSeconds+0.15) direction = -1;
                }
                const velocity = direction === 1 ? speed : speed/2;
                root.scrollTop = Math.max(0, Math.min(root.scrollTop+direction*velocity*elapsed, root.scrollHeight-root.clientHeight));
                previousHeight = root.scrollHeight;
                last = now;
                if (direction === -1 && root.scrollTop <= 1) {
                    root.scrollTop = 0;
                    window.__fhScrollResult = {complete: reachedBottom, reason: 'returned_to_top',
                                              return_complete: true, direction: 'up'};
                    return window.__fhScrollResult;
                }
            }
            return {complete: reachedBottom, reason: 'scroll_blocked', return_complete: false};
        } finally {
            for (const [key, value, priority] of savedStyles) {
                if (value) root.style.setProperty(key, value, priority);
                else root.style.removeProperty(key);
            }
        }
    }""",
        {"seconds": remaining, "speed": speed},
    )
    if telemetry:
        telemetry.emit(
            "scroll_finished",
            {
                "duration_s": time.monotonic() - started,
                "result": result,
                "geometry": page.evaluate(
                    "({y:scrollY,height:document.scrollingElement?.scrollHeight,viewport:innerHeight})"
                ),
            },
        )
    return result


def show_completion(page, *, seconds=5, failed=False, log=print):
    message = "Работа завершилась с ошибкой" if failed else "Работа завершена"
    log(f"{message}. Браузер закроется через {seconds} секунд.")
    if page.is_closed():
        return
    try:
        page.evaluate(
            """({message, seconds}) => {
            const box = document.createElement('div');
            box.id = 'shot-completion-notice';
            box.style.cssText = 'position:fixed;top:16px;right:16px;z-index:2147483647;background:#16302b;color:white;padding:20px;border:2px solid #67e8b2;border-radius:12px;font:18px sans-serif;box-shadow:0 3px 20px #0008';
            document.documentElement.appendChild(box);
            const end = Date.now() + seconds*1000;
            const update = () => {
                box.textContent = message + '. Закрытие через ' + Math.max(0, Math.ceil((end-Date.now())/1000)) + ' с';
            };
            update();
            const timer = setInterval(() => {update(); if (Date.now() >= end) clearInterval(timer);}, 200);
        }""",
            {"message": message, "seconds": seconds},
        )
        page.wait_for_timeout(seconds * 1000)
    except Exception as error:
        log(f"Уведомление недоступно: {type(error).__name__}")


def inspect_page(page, *, ready="body", prepare=None, **options):
    # Замыкание reuse_page возвращает уже открытую вкладку: goto и повторной загрузки здесь нет.
    # fetch_page использует её для подписки, выполнения prepare и получения свежего raw.
    def reuse_page(url):
        return page

    reuse_page.page = page
    return fetch_page(page.url, open_page=reuse_page, ready=ready, prepare=prepare, **options)


###############################################################################
# ФАЙЛЫ: ответы страницы и штатные загрузки без повторного HTTP-запроса
###############################################################################


@contextmanager
def capture_files(page):
    captured = {
        "responses": {},
        "downloads": {},
        "pages": [],
        "ui_responses": [],
        "media": {},
        "media_bytes": 0,
    }

    def ui_response(response):
        target = urlsplit(response.url)
        if target.hostname == "freelancehunt.com" and re.fullmatch(
            r"/(?:ua/|ru/|en/)?showcase/data/\d+/?", target.path
        ):
            headers = response.headers
            captured["ui_responses"].append(
                {
                    "path": target.path,
                    "status": response.status,
                    "content_type": headers.get("content-type"),
                    "cf_mitigated": headers.get("cf-mitigated"),
                }
            )
            del captured["ui_responses"][:-64]

    def finished(request):
        target = urlsplit(request.url)
        if target.scheme != "https" or target.hostname != "content.freelancehunt.com":
            return
        response = request.response()
        if response is not None and "responses" in captured:
            versions = captured["responses"].setdefault(request.url, [])
            versions.append(response)
            del versions[:-64]
            if len(captured["responses"]) > 256:
                captured["responses"].pop(next(iter(captured["responses"])))

    def downloaded(download):
        captured["downloads"][download.url] = download

    def attach(tab):
        tab.on("download", downloaded)
        captured["pages"].append(tab)

    media_session = capture_media(page, captured)
    for tab in page.context.pages:
        attach(tab)
    page.context.on("page", attach)
    page.context.on("requestfinished", finished)
    page.context.on("response", ui_response)
    try:
        yield captured
    finally:
        try:
            media_session.detach()
        finally:
            page.context.remove_listener("response", ui_response)
            page.context.remove_listener("requestfinished", finished)
            page.context.remove_listener("page", attach)
            for tab in captured["pages"]:
                tab.remove_listener("download", downloaded)
            captured.clear()


def read_loaded_file(captured, url, *, max_bytes):
    target = urlsplit(url)
    if target.scheme != "https" or target.hostname != "content.freelancehunt.com":
        raise ValueError("Unsupported file host")
    download = captured["downloads"].get(url)
    if download is not None:
        error = download.failure()
        if error:
            raise ValueError("Browser download failed")
        path = Path(download.path())
        if path.stat().st_size > max_bytes:
            raise ValueError("File exceeds byte limit")
        return {
            "body": path.read_bytes(),
            "headers": {},
            "status": 200,
            "suggested_filename": download.suggested_filename,
            "method": "browser_download",
        }
    responses = list(captured["responses"].get(url, []))
    responses.extend(
        item for item in captured.get("media", {}).values() if item.url == url and item.value
    )
    if not responses:
        return None
    complete = next((item for item in reversed(responses) if item.status == 200), None)
    if complete is None:
        return read_media_ranges(responses, max_bytes=max_bytes)
    response = complete
    headers = response.headers
    length = headers.get("content-length")
    if length and int(length) > max_bytes:
        raise ValueError("File exceeds byte limit")
    body = response.body()
    if len(body) > max_bytes:
        raise ValueError("File exceeds byte limit")
    return {
        "body": body,
        "headers": {
            key: value
            for key, value in headers.items()
            if key in ("content-type", "content-length", "content-encoding", "content-disposition")
        },
        "status": response.status,
        "method": "page_response",
    }


class MediaResponse:
    status = 206

    def __init__(self, url, headers):
        self.url = url
        self.original_headers = headers
        self.value = bytearray()
        self.failed = False

    @property
    def headers(self):
        headers = dict(self.original_headers)
        start, _, total = map(
            int, re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", headers["content-range"]).groups()
        )
        headers["content-range"] = (
            f"bytes {start}-{start + len(self.value) - 1}/{total}"  # Только фактически полученный непрерывный префикс.
        )
        headers["content-length"] = str(len(self.value))
        return headers

    def body(self):
        return bytes(self.value)


def capture_media(page, captured):
    session = page.context.new_cdp_session(page)
    limit = 256 * 1024 * 1024  # Общий предел буферов видео одной файловой подписки.

    def append(item, data, *, prefix=False):
        if item.failed:
            return
        body = base64.b64decode(data)
        start, end, _ = map(
            int,
            re.fullmatch(
                r"bytes (\d+)-(\d+)/(\d+)", item.original_headers["content-range"]
            ).groups(),
        )
        if (
            captured["media_bytes"] + len(body) > limit
            or len(item.value) + len(body) > end - start + 1
        ):
            captured["media_bytes"] -= len(item.value)
            item.value.clear()
            item.failed = True
            return
        captured["media_bytes"] += len(body)
        if prefix:
            item.value[:0] = (
                body  # События могут прийти во время send; bufferedData всегда предшествует им.
            )
        else:
            item.value.extend(body)

    def response(event):
        data = event["response"]
        headers = {key.lower(): str(value) for key, value in data["headers"].items()}
        target = urlsplit(data["url"])
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", headers.get("content-range", ""))
        if (
            target.scheme != "https"
            or target.hostname != "content.freelancehunt.com"
            or data["status"] != 206
            or not data.get("mimeType", "").startswith(("video/", "audio/"))
            or headers.get("content-encoding", "identity") != "identity"
            or not match
        ):
            return
        start, end, total = map(int, match.groups())
        if not 0 <= start <= end < total <= limit or len(captured["media"]) >= 128:
            return
        item = MediaResponse(data["url"], headers)
        captured["media"][event["requestId"]] = item
        try:
            result = session.send(
                "Network.streamResourceContent", {"requestId": event["requestId"]}
            )  # Подписка на байты, не HTTP-запрос.
            append(item, result["bufferedData"], prefix=True)
        except Exception:
            captured["media_bytes"] -= len(item.value)
            item.value.clear()
            item.failed = (
                True  # Завершённый ответ остаётся доступен через обычный Playwright Response.
            )

    def received(event):
        item = captured["media"].get(event["requestId"])
        if item is not None and event.get("data"):
            append(item, event["data"])

    session.on("Network.responseReceived", response)
    session.on("Network.dataReceived", received)
    session.send("Network.enable")
    return session


def read_media_ranges(responses, *, max_bytes):
    parts = []
    identity = None
    mime = None
    total = None
    for response in responses:
        if response.status != 206:
            continue
        headers = response.headers
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", headers.get("content-range", ""))
        if not match:
            continue
        start, end, size = map(int, match.groups())
        if size > max_bytes:
            raise ValueError("File exceeds byte limit")
        if not 0 <= start <= end < size:
            raise ValueError("Invalid media range")
        tag = headers.get("etag") or headers.get("last-modified")
        if identity is not None and (
            identity != tag or total != size or mime != headers.get("content-type")
        ):
            raise ValueError("Media changed between range responses")
        if parts and (not tag or not identity or tag.startswith("W/") or identity.startswith("W/")):
            raise ValueError("Cannot verify range representation")
        identity, total, mime = tag, size, headers.get("content-type")
        body = response.body()
        if len(body) != end - start + 1:
            raise IncompleteFile("Media range body is incomplete")
        parts.append((start, end, body))
    if not parts:
        raise ValueError("Loaded file HTTP error")
    parts.sort(key=lambda item: item[0])
    output = bytearray()
    for start, end, body in parts:
        if start > len(output):
            raise IncompleteFile("Only a partial media response is loaded")
        overlap = min(len(body), len(output) - start)
        if bytes(output[start : start + overlap]) != body[:overlap]:
            raise ValueError("Conflicting media ranges")
        output.extend(body[overlap:])
    if len(output) != total:
        raise IncompleteFile("Only a partial media response is loaded")
    return {
        "body": bytes(output),
        "status": 200,
        "headers": {
            "content-type": mime or "application/octet-stream",
            "content-length": str(total),
        },
        "method": "page_response_ranges",
        "range_count": len(parts),
    }


@contextmanager
def browser_shot_session(*, profile_id=None, headless=False):
    """Готовит одну сессию для циклов и закрывает её после работы."""
    import sys

    from ..internals.pool import make_fetch, shots

    log = lambda message: print(message, file=sys.stderr, flush=True)
    with browser_session(
        root=Path(__file__).resolve().parents[3], profile_id=profile_id, log=log, headless=headless
    ) as open_page:
        # ВТОРОЕ ЗАМЫКАНИЕ: collect сохраняет доступ к open_page этой сессии.
        # main видит только collect, но каждый её вызов передаёт в shots тот же open_page.
        # yield ниже отдаёт функцию main и ПРИОСТАНАВЛИВАЕТ эту функцию внутри with:
        # браузер остаётся открытым, пока main получает и сохраняет результаты.
        # После выхода main из with shot_session() исполнение продолжится в finally.
        # Именно контекстный менеджер обеспечивает время жизни браузера, не само замыкание.
        with capture_files(open_page.page) as captured:
            file_fetch = make_fetch(
                open_page,
                captured=captured,
                reuse=False,
                pause=lambda seconds: open_page.page.wait_for_timeout(seconds * 1000),
                log=log,
            )

            def collect(
                target,
                *,
                kind=None,
                on_result=None,
                on_error=None,
                on_raw=None,
                first_page_only=False,
            ):
                return shots(
                    target,
                    open_page=open_page,
                    kind=kind,
                    on_result=on_result,
                    on_error=on_error,
                    on_raw=on_raw,
                    pause=lambda seconds: open_page.page.wait_for_timeout(seconds * 1000),
                    log=log,
                    fetch=file_fetch,
                    first_page_only=first_page_only,
                )

            failed = False
            try:
                yield collect  # main получает функцию; браузер и захват живут до выхода из with.
            except BaseException:
                failed = True
                raise
            finally:
                show_completion(open_page.page, seconds=5, failed=failed, log=log)
