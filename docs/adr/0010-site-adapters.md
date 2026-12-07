# ADR-0010: Три слоя — шлюз, адаптер сайта, парсер

- **Status:** Accepted, Supersedes пункты 1–2 ADR-0003 в части lease и транспорта; уточняет ADR-0001
- **Date:** 2026-12-06

## Context

После перехода на Request Gateway (ADR-0001) в парсерах и сборщиках оставалось много своего сетевого кода: `transport.py` с `HubTransport` (сессии шлюза, curl_cffi, lease, cookies, разбор challenge), `network.py`, `upwork/polite.py` и `freelancehunt/internals/polite.py` (паузы и остывание по выходному IP, `rates.json`), выбор маршрута Upwork и опции `--provider`, `--per-ip`, `--pause`, `--workers` у общего CLI, мёртвый прямой путь к Hub, браузерные обёртки и Node-скрипты Upwork. Каждая площадка решала одни и те же сетевые вопросы по-своему, а правка защиты или пауз требовала правки сборщиков.

06.12.2026 Ars ([issue #105](https://github.com/bezvozni/fl-curiosity/issues/105)): специфика ресурса, которая не касается шлюза и не является разбором, — третий модуль; задача шлюза остаётся прежней; старое удалять нещадно, без «франкенштейна».

## Decision

1. **Шлюз** (`bezvozni/request-gateway`, его ведёт отдельный чат, мы его не правим): сеть, маршруты, сессии, cookies, защита, CAPTCHA, паузы и остывание. В коде к нему ходит только `gateway.py`: `fetch(url) -> Response` через `GET /v1/fetch`, `ready()` через `/v1/health`. `GatewayBusy` — шлюз занят или недоступен (попытка не тратится), `HTTPFailure` — ответ сайта не 2xx или окончательный отказ.
2. **Адаптер сайта** — `<площадка>/fetch.py`: хосты, API, заголовки запроса (Range, Accept, XHR), докачка медиа, смысл особых ответов сайта (приватный заказ Upwork). Наружу — `get(url) -> Response`; у Fiverr ещё `media(url)`, у Freelancehunt — `reviews`, `file`, `youtube`.
3. **Парсеры, сборщики, очереди и базы** сети не знают: получают `get` адаптера (в тестах — подменный), разбирают и пишут. Guard `network_outside_gateway` в `check.py` запрещает сетевые библиотеки вне `gateway.py` (yt-dlp — только в адаптере, он идёт через прокси шлюза) и `gateway.fetch*` вне адаптеров.
4. Чего шлюз пока не умеет, закрывает **заглушка** в `gateway.py`, помеченная `STUB` и номером требования в [docs/gateway-requests.md](../gateway-requests.md): `fetch_with_headers` (заголовки и чужие хосты через сессию шлюза), `session_proxy` (прокси для yt-dlp), `Pace` (минимальный промежуток между запросами площадки). Когда шлюз научится, заглушка удаляется, адаптер переходит на `fetch`.
5. Удалены без совместимости: `transport.py`, `network.py`, оба `polite.py`, `freelancehunt/internals/async_pool.py`, `youtube.py`, браузерные обёртки FH (`legacy/browser*.py`, `runs_main.py`, `backfill_profiles.py`, `profiles.py`), `upwork/upwork.py`, `upwork/http.py`, Node-скрипты Upwork, опции `--provider`, `--per-ip`, `--pause`, `--workers` общего CLI, `--browser-fixtures` проверки.

## Consequences

- **Плюсы:** одно место для сети и одно место для специфики площадки; смена защиты, маршрутов или пауз не трогает сборщики; новый сайт = адаптер + парсер.
- **Компромиссы / ограничения:** пока шлюз не ставит паузы, адаптер ждёт сам и только внутри одного процесса (Upwork 2 с, Freelancehunt 1 с, Fiverr 0,2 с между началами запросов); прежнего учёта по выходному IP и остывания после 403/429 нет до требования 2. Команды запуска на ПК со старыми флагами (`start-collectors.ps1`) нужно поправить вместе с выкладкой.

Обновление 06.12.2026 ([issue #107](https://github.com/bezvozni/fl-curiosity/issues/107)): шлюз принял требование 1 (`POST /v1/fetch` с `headers`, CDN Fiverr — домен Fiverr). Заглушка `fetch_with_headers` с curl_cffi удалена; медиа Fiverr и отзывы Freelancehunt идут через `fetch(url, headers=...)`. Ответы шлюза: 503 — `GatewayBusy` (попытка не тратится), 400 и 502 — ошибка страницы с повтором по ADR-0008.

Обновление 07.12.2026 ([issue #109](https://github.com/bezvozni/fl-curiosity/issues/109)): шлюз (sha-b4e59ac, PR #58 и #60, решения D-135 и D-136) отвечает одним из трёх исходов (`outcome`: `page`, `unavailable`, `failed`), сам держит паузы и остывание после 429 (`503 rate_limited` с общим `retry_after`) и не отдаёт страницы защиты как страницу. Удалены заглушка `Pace` и паузы адаптеров, проверки challenge в парсерах Fiverr и Upwork, `BlockedError`, разбор 429 и «Browser challenge» в отчётах Freelancehunt и Upwork. `GatewayBusy` ждёт `retry_after` шлюза (без него 60 с), 400 — `GatewayRejected` (ошибка нашего запроса). У `Response` есть `replaced`; цепочек с `key` у адаптеров пока нет, поэтому перезапускать нечего.

Обновление 07.12.2026 (request-gateway#65): после ответа `unavailable` ждёт весь процесс, а не только получивший его работник: `gateway.fetch` до конца `retry_after` (без него 60 с) отвечает `GatewayBusy("gateway_paused")` без запроса, сборщики Fiverr и Freelancehunt в это время не берут задания (Upwork уже держал `gateway_busy_until`). Каждый 503 шлюза пишется в `data/gateway-unavailable.jsonl`: время UTC, `error`, `retry_after`, сайт.

## Verification

- `check.py` — guard `network_outside_gateway`: сеть только в `gateway.py`, `gateway.fetch*` только в `<площадка>/fetch.py`.
- `tests/core/test_check_guards.py` — guard на синтетических нарушениях.
- `tests/core/test_gateway.py` — `fetch`, три исхода (`page`, `unavailable` с `retry_after`, `failed` 400/502), `replaced`, заглушка `session_proxy`.
- `tests/upwork/test_fetch.py` — адаптер Upwork: приватный заказ, переход за пределы сайта, публичные причины.
- `tests/freelancehunt/test_collect.py` (до ADR-0013: tests/freelancehunt/test_http.py) — raw-шот Freelancehunt поверх подменного адаптера (`get`, `reviews`, `file`, `youtube`).
- `tests/fiverr/test_collect.py` — сборщик Fiverr с подменными `page` и `media`.

Обновление 07.12.2026 (ответ сессии шлюза): без `retry_after` пауза растёт 30 с → 60 с → 120 с… до 5 мин и сбрасывается после первой страницы (`gateway.BUSY_PAUSE`, `BUSY_PAUSE_MAX`). В журнале 503 код шлюза — `http_status`; поле `status` внутри ответа шлюза его больше не подменяет. Проверка: `tests/core/test_gateway.py`.
