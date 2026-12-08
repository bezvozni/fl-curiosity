# Телеметрия сборщиков: OpenTelemetry

С 07.12.2026 ([issue #139](https://github.com/bezvozni/fl-curiosity/issues/139),
[ADR-0014](docs/adr/0014-opentelemetry.md)) сборщики Fiverr, Upwork и Freelancehunt шлют
трассы, метрики и логи по стандарту OpenTelemetry. Правила взяты из общего навыка `telemetry`
(`D:/coding-agents/telemetry/skills/telemetry`, `references/conventions.md`). Данные идут в
общий стек на ПК: Alloy (`http://127.0.0.1:4318`), затем Tempo, Prometheus и Loki, смотреть в
Grafana (`http://127.0.0.1:8890`). Прежняя самописная телеметрия удалена: `telemetry.observe`,
`kit/track.py`, `state_snapshot`, события на каждый счётчик и `upwork/observations.py`.

## Запуск

Код ставит отметки только через API OpenTelemetry (`telemetry.py`). SDK, отправку и
автоинструментацию (`threading`, `urllib`, `logging`) включает обёртка запуска `opentelemetry-instrument`:

```powershell
$env:OTEL_SERVICE_NAME = "parser-fiverr"   # parser-upwork, parser-freelancehunt
$env:OTEL_RESOURCE_ATTRIBUTES = "service.namespace=coding-agents,deployment.environment.name=prod,service.version=<коммит>"
$env:OTEL_EXPORTER_OTLP_ENDPOINT = "http://127.0.0.1:4318"
$env:OTEL_EXPORTER_OTLP_PROTOCOL = "http/protobuf"
$env:OTEL_BSP_SCHEDULE_DELAY = "200"       # трассы раз в 0,2 с: стек на том же ПК
$env:OTEL_BLRP_SCHEDULE_DELAY = "200"      # логи раз в 0,2 с
$env:OTEL_METRIC_EXPORT_INTERVAL = "1000"  # метрики раз в 1 с
$env:OTEL_SEMCONV_STABILITY_OPT_IN = "http,database"
$env:OTEL_EXPORTER_OTLP_TIMEOUT = "2"   # выключенный стек задерживает выход на секунды, а не на ~20 с
<venv>\Scripts\opentelemetry-instrument.exe python -X utf8 -B run.py --module fl_curiosity.runs.fiverr_collect --workers 8 --media-workers 2
```

Пакеты закреплены в `requirements-parsing.txt`. Логи в Loki отправляет `opentelemetry-instrumentation-logging`; старую переменную `OTEL_PYTHON_LOGGING_AUTO_INSTRUMENTATION_ENABLED` не ставить: с ней пакет отключается и логи не уходят (проверено на ПК 07.12.2026, версии 0.67b1). Автозапуск на ПК
(`headless/autostart/start-collectors.ps1`) запускает так все три сборщика. Тестовая версия
ставит `deployment.environment.name=test`.

Без обёртки или с `OTEL_SDK_DISABLED=true` каждый вызов в `telemetry.py` ничего не делает, и
сборщик работает так же. Если стек выключен, теряется только телеметрия: экспорт идёт в
фоновых потоках SDK и сбор не ждёт его.

## Карта отметок

| Место (файл:функция) | Что происходит | Сигнал | Имя | Атрибуты |
|---|---|---|---|---|
| `collection/collector.py:Collector.one` | одна страница очереди от взятия до записи | span (корень трассы) | `collect page` (`collect file` для медиа) | `parser.platform`, `parser.task.kind`, `parser.task.attempt`, `url.full`; итог: `parser.outcome`, `parser.records`, `parser.records.new`, `parser.versions`, `parser.queued`, `parser.file.bytes`, `http.response.status_code`, `error.type`, при ожидании шлюза `parser.wait.reason`, `parser.wait.seconds`, `parser.gateway.error` |
| `collection/collector.py:Collector.step` | взять страницу из очереди | span | `take task` | время взятия (пишется после, когда задание нашлось; пустой опрос трассы не даёт) |
| `collection/collector.py:Collector.attempt` | запрос страницы через адаптер и шлюз | span | `fetch page` / `fetch file` | `http.response.status_code`; сбой — событие exception и ERROR; шлюз недоступен — без ERROR, только `parser.gateway.error` (код шлюза) |
| `gateway.py:call` | POST в шлюз `/v1/fetch` | авто (urllib) | `POST` | ставит инструментация, с заголовком `traceparent` (шлюз продолжит трассу, когда сам будет слать OTel) |
| `collection/collector.py:save` | разбор страницы видом из `kinds/` | span | `parse page` | ошибка разбора: исключение и статус ERROR |
| `collection/collector.py:save` | запись в базу одной транзакцией | span | `save records` / `save file` | |
| `collection/collector.py:Collector.step` | шлюз сказал «недоступен», ждут все работники | span | `wait gateway` | `parser.platform`, `parser.wait.reason=gateway_unavailable`, `parser.wait.seconds` |
| `collection/collector.py:Collector.idle` | готовых страниц нет | span | `wait queue` | `parser.platform`, `parser.wait.reason=queue_empty`, `parser.wait.seconds` |
| `telemetry.py:Work.end` | страница закончена | счётчик | `parser.tasks` | `parser.platform`, `parser.task.kind`, `parser.outcome`, `error.type` |
| там же | её время, от взятия до конца | гистограмма | `parser.task.duration` (s; границы 0.05, 0.1, 0.25, 0.5, 1, 2, 4, 8, 16, 32, 64, 128) | `parser.platform`, `parser.task.kind`, `parser.outcome` |
| `telemetry.py:Work.saved` | новые версии в базе | счётчик | `parser.records.saved` | `parser.platform`, `parser.task.kind` |
| `telemetry.py:queue_sizes` | очередь (читается фоновым потоком раз в 15 с, только чтение; не при отправке: подсчёт занимал до 1,3 с и задерживал экспорт, #159) | наблюдаемый gauge | `parser.queue.size` | `parser.platform`, `parser.task.kind`, `parser.queue.status` (`pending` — ещё не собрана, `done` — собрана и ждёт обновления, `failed`, `gone`) |
| `telemetry.py:queue_ready` | сколько страниц можно брать прямо сейчас (новые и подошедшие обновления/повторы) — настоящий хвост работы | наблюдаемый gauge | `parser.queue.ready` | `parser.platform`, `parser.task.kind` |
| `telemetry.py:waiting` | ожидания работников | счётчик и гистограмма | `parser.waits`, `parser.wait.duration` (s) | `parser.platform`, `parser.wait.reason` |
| `collection/collector.py:Collector.run` | сборщик запущен | лог INFO | | площадка, число работников, база |
| `gateway.py:pause` | шлюз недоступен, начата общая пауза (одна строка на паузу) | лог WARNING | | код шлюза, секунды |
| `collection/collector.py:Collector.failed` | страница брошена после последней попытки | лог WARNING | | площадка, вид, URL, ошибка |
| `collection/collector.py:Collector.work` | ошибка вокруг очереди (база занята и т.п.) | лог ERROR | | площадка, ошибка |
| `collection/collector.py:run_forever` | падение всего прогона и перезапуск, или все работники вышли | лог ERROR / WARNING | | площадка, пауза |

Имя трассировщика и метра — `fl_curiosity.collector`, логгер — `fl_curiosity`.

## Исход страницы (`parser.outcome`)

| Значение | Когда | Статус span |
|---|---|---|
| `done` | страница сохранена, есть новое: новая сущность или новая версия | OK |
| `unchanged` | страница сохранена, нового нет: содержимое совпало с последней версией (новое значение словаря, описано здесь) | OK |
| `unavailable` | 404/410: страницы больше нет, в очереди `gone` | OK |
| `postponed` | шлюз недоступен (`GatewayBusy`): до сайта ничего не дошло, попытка не потрачена, страница ждёт; `parser.wait.reason=gateway_unavailable`, код шлюза в `parser.gateway.error` (span) | OK, это ожидание, `error.type` нет |
| `retry` | сбой, страница будет повторена после паузы (`error.type` — HTTP-статус сайта, иначе код шлюза, когда шлюз сдался на странице (`captcha_unsolved` и т.п.), иначе класс ошибки: `ParseError`, `ValueError`) | ERROR |
| `failed` | сбой на последней попытке, страница брошена (`failed` в очереди), плюс лог WARNING | ERROR |

Подробности сбоя (тело ответа, заголовки, трассировка) по-прежнему пишутся в файл
`incidents/` папки сборщика. В телеметрию тела и заголовки не попадают.

До 07.12.2026 (PR этой правки) ожидание шлюза считалось `retry` с `error.type=GatewayBusy`, ошибка
шлюза без HTTP-статуса — `error.type=HTTPFailure`, а `parser.queue.size` не делился по видам.

## Что не передаётся

Тела ответов и HTML, заголовки, cookie, секреты, накопленное состояние и списки ошибок. URL
страниц — публичные адреса сайтов. Атрибуты метрик — только площадка, вид, исход, причина
ожидания, статус очереди и короткий код ошибки.

## Файл пульса

`status.json` в папке сборщика остаётся: утренний отчёт читает его возраст. Это не телеметрия.

## Проверка

- Офлайн: `tests/core/test_telemetry.py` (экспорт в память: имена и вложенность spans, исходы,
  статус ERROR, метрики).
- На ПК (шаг 8 навыка):
  - Loki: `curl -sG http://127.0.0.1:3100/loki/api/v1/query_range --data-urlencode 'query={service_name="parser-fiverr"}' --data-urlencode limit=20`;
  - Prometheus: `curl -sG http://127.0.0.1:9090/api/v1/query --data-urlencode 'query={job="coding-agents/parser-fiverr"}'`;
  - трассы: Grafana, Traces Drilldown, сервис `parser-fiverr`.
