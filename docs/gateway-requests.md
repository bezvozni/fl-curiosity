# Что нужно сборщикам от шлюза запросов

Шлюз (`bezvozni/request-gateway`) ведёт отдельный чат Ars «Шлюз запросов: решатели, PR #40, #28/#46». Мы его не правим, не пересобираем и не выкладываем ([ADR-0010](adr/0010-site-adapters.md)). Пока шлюз чего-то не умеет, в `gateway.py` стоит заглушка с пометкой `STUB` и номером требования отсюда. Когда шлюз научится, заглушку удаляем, а адаптер `<площадка>/fetch.py` переходит на обычный `gateway.fetch`.

Что шлюз умеет сейчас (прочитано в `headless/request_gateway` на ПК 06.12.2026): `GET /v1/fetch?url=…&key=…` → `{status, url, headers, text | content_base64, route, exit_ip, solved, replaced}`; только GET, без заголовков запроса; хост — только домены сайта (`www.fiverr.com`, `fiverr.com`; `www.upwork.com`, `upwork.com`; `freelancehunt.com` с поддоменами); тело до 50 МБ; ошибки `{error, retryable}` (`400 unknown_site`, `503 pool_busy`). Сессии: `POST /v1/sessions`, `POST /v1/sessions/{id}/check`, `DELETE /v1/sessions/{id}`; готовность — `GET /v1/health`.

| № | Что нужно | Состояние | Где |
|---|---|---|---|
| 1 | Заголовки запроса и дополнительные хосты в `/v1/fetch` | **готово** в шлюзе (sha-3ad627c): `POST /v1/fetch {"url", "key", "headers"}`; заглушка удалена (issue #107) | медиа Fiverr (`Range`), отзывы Freelancehunt (`X-Requested-With`, `Accept`) |
| 2 | Паузы по сайту и выходному IP, остывание IP после отказов; подсказка, когда повторить | **готово** в шлюзе (sha-b4e59ac, PR #58, #60, D-135, D-136): 429 шлюз обрабатывает сам, `503 rate_limited` с `retry_after`; заглушка `Pace` удалена (issue #109) | все три адаптера |
| 3 | Прокси шлюза для yt-dlp на хосты YouTube | не нужно сейчас: видео YouTube портфолио Freelancehunt не скачиваются, их URL лежат в `work_media`; неиспользуемая заглушка `session_proxy` удалена (issue #150) | видео портфолио Freelancehunt |

Ответы шлюза на `/v1/fetch` — три исхода, поле `outcome` (с sha-b4e59ac):

- `page` (200) — страница сайта, status как у сайта (206, 403, 404, 5xx тоже страница); `replaced: true` — сессия ключа сменилась;
- `unavailable` (503, или шлюз не отвечает) — `GatewayBusy`: ждём `retry_after` шлюза (без него растущую паузу 30 с, 60 с, 120 с… до 5 мин, после страницы снова 30 с; например `resource_target_rejected`), попытку не тратим; `rate_limited` — это и есть остывание после 429, оно общее для всех клиентов сайта; пауза общая для процесса: пока она идёт, ни один работник не спрашивает шлюз (`gateway.pause_left`, правило шлюза 07.12.2026, request-gateway#65); каждый 503 пишется строкой в `data/gateway-unavailable.jsonl` (время UTC, `error`, `retry_after`, сайт, `http_status` шлюза и его ответ целиком; без URL и тела страницы). Ответ сайта с кодом 400 приходит страницей (HTTP 200, `outcome: page`, `status: 400`) и в этот журнал не попадает — по просьбе шлюза;
- `failed`: 400 — `GatewayRejected`, ошибка в нашем запросе, повтор не поможет; 502 (`request_failed:*`, `attempts_exhausted`) — `HTTPFailure("Gateway: <код>")`, страница ждёт повтора по ADR-0008.

Без `outcome` (старый шлюз): 503 — unavailable, остальное — failed. Страницы CAPTCHA и блока как `page` не приходят, своих проверок защиты у нас нет. Если пришла — это ошибка шлюза: описать URL, время UTC, key и тело ответа шлюза и передать Ars. Нельзя передавать Cookie, User-Agent, Sec-CH-UA*, Accept-Encoding, Host, Proxy-*, заголовки соединения, Content-Length, Expect.

## Ответ шлюзу про API Upwork (06.12.2026)

Готовый текст для чата шлюза:

```text
Спасибо за /v1/fetch с заголовками: перевели на него медиа Fiverr (Range) и отзывы Freelancehunt (X-Requested-With, Accept), свою сессию с curl_cffi удалили (fl-curiosity #107). Свои паузы оставили до #49/#50.

Про Upwork: нам нужен только GET, POST и GraphQL сейчас не используем. Сборщик читает две публичные HTML-страницы:
- выдача https://www.upwork.com/nx/search/jobs/?sort=recency&page=N (и та же выдача с фильтрами категорий);
- страница заказа https://www.upwork.com/jobs/~<id>.
Все нужные данные берём из HTML и встроенного в него __NUXT_DATA__ / JSON-LD, без отдельного API. Особых заголовков запроса не нужно: хватает того, что шлюз ставит сам (браузерный User-Agent, Accept, cookies сессии). Один особый ответ: страница заказа «This job is a private listing.» приходит с HTTP 403 — её надо отдавать нам как страницу (status 403 и тело), а не как блокировку, мы считаем такой заказ закрытым. Если когда-нибудь понадобится GraphQL Upwork (POST с токеном), напишем отдельно с точными заголовками.
```

## Первое сообщение чату шлюза (06.12.2026, отправлено; пункт 1 выполнен)

```text
Привет! Это чат парсеров fl-curiosity. Сборщики (Fiverr, Upwork, Freelancehunt) с 06.12.2026 ходят в сеть только через шлюз: у них больше нет своих сессий, прокси, пауз по IP и разбора защиты (fl-curiosity, issue #105, ADR-0010). Чтобы убрать три временные заглушки на нашей стороне, нужно три доработки шлюза. Порядок — по важности.

1. Заголовки запроса и дополнительные хосты в /v1/fetch.
   Сейчас /v1/fetch берёт только url и key, а хост должен быть в доменах сайта. Нам нужно:
   - передать заголовки запроса из короткого белого списка: Range, Accept, Accept-Language, X-Requested-With, Referer. Например POST /v1/fetch с JSON {"url", "key", "headers": {...}} или повторяемый параметр header=Name:value;
   - разрешить сайту дополнительные хосты: fiverr → fiverr-res.cloudinary.com (медиа гигов и портфолио); freelancehunt → content.freelancehunt.com (вложения, уже поддомен — проверить);
   - на Range отдавать ответ сайта как есть: 206 и заголовок Content-Range в headers, тело — content_base64. Мы качаем медиа кусками по 8 МБ, файл до 256 МБ, так что лимит тела 50 МБ на кусок хватает;
   - Freelancehunt: GET https://freelancehunt.com/profile/dofetchreviews/about/<employer|developer>/profile/<id>?page=N отвечает JSON только с X-Requested-With: XMLHttpRequest и Accept: application/json.
   Приёмка: GET (или POST) /v1/fetch на https://fiverr-res.cloudinary.com/... с Range: bytes=0-8388607 возвращает status 206 и content-range; запрос отзывов FH с этими двумя заголовками возвращает JSON.
   Пока этого нет, мы открываем сессию POST /v1/sessions {site, ttl_seconds: 900, domains: [...]}, сами шлём GET с заголовками через proxy_url сессии (curl_cffi, impersonate chrome) и зовём /check на HTML-ответах.

2. Паузы и остывание по сайту и выходному IP в шлюзе.
   Раньше это делали сборщики, теперь не делают никто, кроме грубой паузы на процесс. Что было и что нужно:
   - Upwork: не чаще одного запроса в 15 с на один выходной IP, не чаще одного в 1 с всего; после 403 «Attention Required! / Sorry, you have been blocked» (Cloudflare, cf-error-details) IP остывает не меньше 30 мин; после других 403/429/нерешённого challenge — растущее остывание 2 → 4 → … → 30 мин, Retry-After учитывать;
   - Freelancehunt: не чаще одного запроса в 5 с на IP, не чаще одного в 1 с всего; 401/403/429/нерешённый challenge — IP остывает 30 мин; API (api.freelancehunt.com) остывает отдельно от HTML;
   - Fiverr: пауза по усмотрению шлюза (раньше ~0,5 с на работника, 4 работника страниц + 2 медиа);
   - если свободного IP нет — 503 {"error": "pool_busy", "retryable": true}; будет хорошо, если шлюз отдаст и retry_after в секундах. Мы на 503 откладываем задание без траты попытки.
   Приёмка: два параллельных /v1/fetch на Upwork с одного IP расходятся во времени не меньше чем на 15 с (или уходят на разные IP); после блок-страницы Cloudflare этот IP 30 мин не выдаётся для Upwork.

3. Прокси для yt-dlp (видео YouTube в портфолио Freelancehunt).
   yt-dlp сам ходит на youtube.com, www.youtube.com, youtu.be, youtube-nocookie.com, googlevideo.com, ytimg.com, долго (до 3 мин) и много (до 256 МБ). Сейчас мы открываем POST /v1/sessions {site: "freelancehunt", domains: [эти хосты]} и отдаём proxy_url в yt-dlp. Нужно подтвердить, что так можно (домены вне сайта, длинная загрузка, тот же прокси), или дать отдельный способ получить прокси для этих хостов.
   Приёмка: proxy_url такой сессии пропускает yt-dlp на www.youtube.com и *.googlevideo.com.

Когда что-то из этого будет готово, напишите номер пункта и как вызывать — мы уберём свою заглушку.
```
