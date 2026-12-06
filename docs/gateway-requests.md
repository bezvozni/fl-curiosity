# Что нужно сборщикам от шлюза запросов

Шлюз (`bezvozni/request-gateway`) ведёт отдельный чат Ars «Шлюз запросов: решатели, PR #40, #28/#46». Мы его не правим, не пересобираем и не выкладываем ([ADR-0010](adr/0010-site-adapters.md)). Пока шлюз чего-то не умеет, в `gateway.py` стоит заглушка с пометкой `STUB` и номером требования отсюда. Когда шлюз научится, заглушку удаляем, а адаптер `<площадка>/fetch.py` переходит на обычный `gateway.fetch`.

Что шлюз умеет сейчас (прочитано в `headless/request_gateway` на ПК 06.12.2026): `GET /v1/fetch?url=…&key=…` → `{status, url, headers, text | content_base64, route, exit_ip, solved, replaced}`; только GET, без заголовков запроса; хост — только домены сайта (`www.fiverr.com`, `fiverr.com`; `www.upwork.com`, `upwork.com`; `freelancehunt.com` с поддоменами); тело до 50 МБ; ошибки `{error, retryable}` (`400 unknown_site`, `503 pool_busy`). Сессии: `POST /v1/sessions`, `POST /v1/sessions/{id}/check`, `DELETE /v1/sessions/{id}`; готовность — `GET /v1/health`.

| № | Что нужно | Заглушка сейчас | Где |
|---|---|---|---|
| 1 | Заголовки запроса и дополнительные хосты в `/v1/fetch` | сессия шлюза + curl_cffi в нашем процессе (`fetch_with_headers`) | медиа Fiverr (`Range`, CDN `fiverr-res.cloudinary.com`), отзывы Freelancehunt (`X-Requested-With`, `Accept`) |
| 2 | Паузы по сайту и выходному IP, остывание IP после отказов | `Pace` в адаптере: один процесс, без учёта IP (Upwork 2 с, Freelancehunt 1 с, Fiverr 0,2 с) | все три адаптера |
| 3 | Прокси шлюза для yt-dlp на хосты YouTube | `session_proxy`: сессия шлюза с доменами YouTube | видео портфолио Freelancehunt |

## Готовый текст для чата шлюза

Ниже — сообщение целиком; его можно переслать в чат шлюза как есть.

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
