# fl-curiosity

Сборщики заказов и исполнителей с Fiverr, Upwork и Freelancehunt в реляционные базы SQLite,
по которым потом ищут работу SQL-агенты и нейросети. Пакет Python — `fl_curiosity`,
рабочая папка на ПК — `D:\coding-agents\earnings\headless\fl-curiosity`.

| Площадка | Что собирает | Подробно |
|---|---|---|
| Fiverr | все категории с фильтрами продавца, выдачи, гиги, продавцы, все отзывы, портфолио, медиа | [fiverr/README.md](fiverr/README.md) |
| Upwork | все новые заказы: свежая выдача, поиски с разбиением, страница каждого заказа один раз | [upwork/README.md](upwork/README.md) |
| Freelancehunt | лента проектов API, страницы проектов со ставками, профили, отзывы, работы портфолио | [freelancehunt/README.md](freelancehunt/README.md) |

## Устройство

Три слоя ([ADR-0010](docs/adr/0010-site-adapters.md)):

1. **Шлюз запросов** (`bezvozni/request-gateway`, его ведёт отдельный чат, здесь не правим): сеть,
   сессии, защита, CAPTCHA, паузы. В коде к нему ходит только `gateway.py`.
2. **Адаптер сайта** `<площадка>/fetch.py`: хосты, API, заголовки, докачка файлов; отдаёт
   `get(url) -> Response`. Чего шлюз пока не умеет — [docs/gateway-requests.md](docs/gateway-requests.md).
3. **Разбор и запись**: парсеры, сборщик и базы сети не знают (guard `network_outside_gateway`).

Одна страница сайта — один файл `<площадка>/kinds/<вид>.py` с общим контрактом `Kind` (`collection/kind.py`):
URL-признак, чистый разбор, `records` (что страница видела, без SQL), к каким страницам ведёт, полнота
([ADR-0006](docs/adr/0006-layout-for-editing.md)). Новая страница — новый файл и строка в `ENTITIES`
реестра `kinds/__init__.py`; новое поле — колонка в `<площадка>/db/schema.sql` и строка в `records`.
Карты сущностей `entity-map/<площадка>.md` генерирует из кода `entity_map.py`.

| Файл | Что делает |
|---|---|
| `collection/collector.py` | общий сборщик: очередь в той же базе, работники страниц и файлов, отчёты сбоев в `incidents/`, пульс `status.json`, самовосстановление |
| `<площадка>/collect.py` | правила площадки для сборщика (`Site`): начальные адреса, порядок видов, частота пересбора, что за чем идёт, какие файлы качать |
| `storage/records.py` | общее устройство баз ([ADR-0012](docs/adr/0012-relational-results.md)): таблица `X` по id сайта, версии `X_version` (новая только при изменении), списки и справочники, `X_current`, очередь, файлы |
| `gateway.py`, `files.py` | единственный сетевой код; скачивание файла кусками через адаптер |
| `model.py`, `<площадка>/parser.py` | канонический `parse(body, url, kind) -> Page` каждой площадки (ADR-0002) |
| `samples.py` | образцы реальных страниц `tests/fixtures/<площадка>/samples/`; `--from-incident` делает образец из отчёта сбоя |
| `telemetry.py` | трассы, метрики и логи OpenTelemetry ([MONITORING.md](MONITORING.md), [ADR-0014](docs/adr/0014-opentelemetry.md)) |
| `storage/integrity.py`, `<площадка>/db/rules.py` | правильность и полнота данных: правила, без которых строка не пишется (страница становится сбоем), и отчёт по всей базе `integrity.json` |
| `report.py` | утренний отчёт: прирост за ночь, свежесть, причины остановки, нарушения данных; без запросов |
| `instance.py`, `paths.py` | основная или тестовая версия ([docs/main-and-test-versions.md](docs/main-and-test-versions.md)) и пути данных |
| `stop.py` | остановка сборщика убийством дерева процессов |
| `tests/guards.py`, `pyproject.toml` | guards репозитория; Black, Ruff и pytest |

Сырые страницы не храним: нужное извлекается сразу, а если чего-то не хватило, правится разбор.
Страница, которая не разобралась, сохраняется отчётом в `incidents/` и повторяется через 1 мин,
5 мин, 30 мин, 2 ч, сутки ([ADR-0008](docs/adr/0008-one-retry-rule.md)); 404/410 окончательны сразу.
CAPTCHA целиком задача шлюза ([ADR-0009](docs/adr/0009-captcha-belongs-to-the-gateway.md)).

## Данные

Базы с результатами (`fiverr.sqlite`, `upwork.sqlite`, `freelancehunt.sqlite`) и скачанные файлы
(`downloads/<площадка>/`) лежат в корне заработка `D:\coding-agents\earnings` (`paths.RESULTS_DIR`,
`FL_CURIOSITY_RESULTS_DIR`), а не в репозитории. Отчёты сбоев, пульс и служебные файлы — в
`data/<площадка>/collect/`. Миграций нет: новое устройство базы строится с нуля.

Правильность данных (Ars, 08.12.2026). Правила площадки (`<площадка>/db/rules.py`, `Rule`) —
триггеры базы: строка, которая не может быть верной (открытый заказ без заголовка, оценка вне
0..5, отрицательная цена), не пишется, вся страница откатывается и становится сбоем с телом в
`incidents/` и повтором по общему правилу; сбор идёт дальше. Правила ставятся заново при каждом
запуске, новое правило не требует нового устройства базы. Раз в 6 ч сборщик пишет
`integrity.json` рядом с `status.json`: `broken` — база неверна (файл SQLite, ключи, строки
против правил, версия чужой сущности); `gap` — чего-то не хватает (столбец, который никто не
заполняет, поле без столбца `unmapped_field`, сданные и повторяемые страницы, проверки полноты
площадки `Check`: отзывов меньше заявленного, заказ из выдачи без своей страницы). Утренний
отчёт показывает и то, и другое.

## Команды

Из корня earnings:

```powershell
python -X utf8 -B fl-curiosity/run.py collect fiverr          # то же: --module fl_curiosity.runs.fiverr_collect
python -X utf8 -B fl-curiosity/run.py collect upwork
python -X utf8 -B fl-curiosity/run.py collect freelancehunt
python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.stop upwork      # остановка
python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.runs.morning_report --hours 12
python -X utf8 -B fl-curiosity/run.py integrity --platform fiverr   # проверка базы
```

Опции сборщика — `--help` (`--db`, `--directory`, `--workers`, `--max-requests N` для пробы;
у Fiverr и Freelancehunt ещё `--files`, `--media-workers`). Каждый сборщик работает до убийства
процесса и после перезапуска продолжает очередь. Команды пользователя лежат в [`runs/`](src/fl_curiosity/runs/); код пакета — в `src/fl_curiosity/`
([ADR-0015](docs/adr/0015-src-layout-and-pytest.md)).

## Проверки

```powershell
pip install -e ".[dev]"                    # пакет из src/ и инструменты разработки
black --check . ; ruff check . ; mypy    # формат, lint и типы
python -X utf8 -m pytest                   # все офлайн-тесты, guards и ссылки ADR
python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.entity_map   # перегенерировать карты
python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.samples --help
```

GitHub Actions ([ci.yml](.github/workflows/ci.yml)) запускает их на каждый PR и push в `main`. Архитектурные решения — [docs/adr/README.md](docs/adr/README.md); каждое привязано к тестам.
Стиль: Black 26.10.1, строка 100 (`pyproject.toml`).
