# Карта сущностей — Ядро коллектора

> Ручная карта (DeepSeek, 05.12.2026; сеть переписана 06.12.2026 по ADR-0010), не генерируется и может отставать от кода. Карты площадок генерирует `entity_map.py`.

Полная схема: все сущности, поля с типами и ограничениями, связи с кардинальностью. Рендерится в Mermaid на GitHub/GitLab/VS Code.

## Диаграмма связей

```mermaid
erDiagram
    Page ||--o{ Record : "records"
    Page ||--o{ Request : "followups"
    runs ||--o{ tasks : "tasks.run_id REFERENCES runs.id"
    tasks ||--|| responses : "responses.task_id REFERENCES tasks.id"
    tasks ||--o{ observations : "observations.task_id REFERENCES tasks.id"
    responses ||--|| tasks : "task_id PRIMARY KEY/REFERENCES tasks.id"
    records ||--o{ observations : "observations.(platform,kind,record_id)"
    observations ||--|| tasks : "task_id REFERENCES tasks.id"
    Store ||--o{ runs : "self.db"
    Store ||--o{ tasks : "self.db"
    Store ||--o{ responses : "self.db"
    Store ||--o{ records : "self.db"
    Store ||--o{ observations : "self.db"
    SiteAdapter ||--o{ Response : "get(url)"
    Response ||--|| Acquisition : "body/status/url"
    Acquisition ||--|| Page : "page"
    FetchPool ||--o{ Acquisition : "results"
    Observation ||--|| WorkerPageContract : "values"
    ParseError
    Record {
        str id "Уникальный идентификатор записи площадки (record_id)"
        str kind "Тип/категория записи (listing, detail, …)"
        str title "Заголовок записи"
        str url "URL записи"
        str description "Описание/текст записи"
        str | None published_at "Время публикации (nullable)"
        dict data "Произвольные данные записи"
    }
    Request {
        str url "URL запроса"
        str kind "Тип запроса (listing, detail)"
    }
    Page {
        list[Record] records "Записи страницы"
        list[Request] followups "Обнаруженные последующие запросы"
        bool complete "Признак полноты разбора страницы"
    }
    collector_schema {
        INTEGER version "Версия схемы коллектора"
    }
    runs {
        TEXT id PK "UUID запуска"
        TEXT platform "Имя площадки"
        TEXT source "Стартовый URL/источник запуска"
        REAL started_at "Время старта (unix epoch)"
        REAL updated_at "Время последнего обновления"
        TEXT status "Статус запуска (running, complete, pending)"
        TEXT mode "Режим: live или replay"
        TEXT scope "Объём сбора (full, discovery, detail); миграция v1→v2 добавляет DEFAULT 'full'"
    }
    tasks {
        INTEGER id PK "Автоинкрементный id задания"
        TEXT run_id FK "Ссылка на запуск"
        TEXT url "URL задания"
        TEXT kind "Тип задания (listing, detail)"
        TEXT status "Статус (pending, running, done, failed; failed = страницы нет, HTTP 404/410)"
        INTEGER attempts "Число попыток"
        REAL ready_at "Время готовности (unix epoch)"
        TEXT owner "Кто взял задание (id работника)"
        TEXT error "Текст ошибки (обрезан до 500 символов)"
    }
    responses {
        INTEGER task_id PK, FK "Id задания (один ответ на задание)"
        REAL fetched_at "Время получения ответа"
        INTEGER status_code "HTTP-код"
        TEXT sha256 "SHA-256 хеш тела"
        BLOB body "Сырое тело ответа"
    }
    records {
        TEXT platform "Имя площадки"
        TEXT kind "Тип записи"
        TEXT record_id "Идентификатор записи"
        TEXT title "Заголовок"
        TEXT url "URL"
        TEXT description "Описание"
        TEXT published_at "Время публикации (nullable, текст)"
        REAL first_seen_at "Время первого наблюдения"
        REAL last_seen_at "Время последнего наблюдения"
        TEXT data_json "Полный снимок записи в JSON"
    }
    observations {
        INTEGER task_id FK "Id задания"
        TEXT platform "Площадка"
        TEXT kind "Тип записи"
        TEXT record_id "Id записи"
        TEXT data_json "Снимок записи на момент задания"
    }
    LostClaim
    Store {
        pathlib.Path path "Путь к файлу БД"
        sqlite3.Connection db "Открытое соединение (row_factory=sqlite3.Row, foreign_keys=ON, journal_mode=WAL, synchronous=FULL)"
    }
    HTTPFailure {
        str message "Сообщение"
        bytes | None body "Тело ответа"
        int status_code "HTTP-код (0 — ответа не было)"
        bool blocked "Признак блокировки"
        bool permanent "Признак необратимой ошибки"
    }
    Acquisition {
        bytes | None body "Тело ответа"
        int status "HTTP-код"
        Page | None page "Разобранная страница"
        Exception | None error "Ошибка получения/разбора"
    }
    AdmissionStopped
    FetchPool {
        list[queue.Queue] inputs "Входные очереди (по одной на работника)"
        queue.Queue results "Очередь результатов"
        list[threading.Thread] threads "Потоки работников"
        callable get "get(url) адаптера сайта"
        threading.Event stop "Событие остановки"
        Observation parent "Родительское телеметрическое наблюдение"
    }
    Response {
        int status "HTTP-код ответа сайта"
        str url "Итоговый URL после переходов"
        bytes body "Тело ответа"
        dict headers "Заголовки ответа"
        str route "Маршрут шлюза (для отчёта)"
    }
    SiteAdapter {
        callable get "get(url) -> Response"
    }
    IncompleteFile {
        str message "Сообщение"
        dict details "Детали ошибки"
    }
    Paths {
        pathlib.Path REPO_ROOT "Корень репозитория (parent файла paths.py)"
        pathlib.Path DATA_DIR "Каталог данных (FL_CURIOSITY_DATA_DIR или REPO_ROOT/data)"
        pathlib.Path FIVERR_DATA "DATA_DIR/fiverr"
        pathlib.Path FREELANCEHUNT_DATA "DATA_DIR/freelancehunt"
        pathlib.Path UPWORK_DATA "DATA_DIR/upwork"
        pathlib.Path DEV_TOOLS "DATA_DIR/dev-tools"
        pathlib.Path TMP_DIR "DATA_DIR/tmp"
        pathlib.Path RESULTS_DIR "Корень результатов (FL_CURIOSITY_RESULTS_DIR или earnings_root())"
        pathlib.Path SHARED_DB "RESULTS_DIR/marketplaces.sqlite"
        pathlib.Path FREELANCEHUNT_DB "RESULTS_DIR/freelancehunt.sqlite (v1, append-only)"
        pathlib.Path FREELANCEHUNT_V2_DB "RESULTS_DIR/freelancehunt-v2.sqlite (v2, по id площадки)"
        pathlib.Path FREELANCEHUNT_V2_WATCH "FREELANCEHUNT_DATA/v2"
        pathlib.Path UPWORK_ORDERS_DB "RESULTS_DIR/upwork-orders.sqlite"
        pathlib.Path UPWORK_DETAILS_DB "RESULTS_DIR/upwork-project-details.sqlite"
        pathlib.Path UPWORK_CATALOGUE_DB "RESULTS_DIR/upwork-catalogue.sqlite"
        pathlib.Path UPWORK_API_DB "RESULTS_DIR/upwork-api.sqlite"
        pathlib.Path FIVERR_DB "RESULTS_DIR/fiverr.sqlite"
        pathlib.Path FIVERR_CATALOGUE_DB "RESULTS_DIR/fiverr-catalogue.sqlite"
        pathlib.Path FREELANCEHUNT_API_DB "RESULTS_DIR/freelancehunt-api.sqlite"
    }
    Observation {
        str worker_name "Имя работника"
        Observation | None parent "Родительское наблюдение (агрегация счётчиков)"
        object publisher "Публикатор SDK (Reporter)"
        str project "Проект/площадка"
        threading.RLock lock "Замок значений"
        dict values "Публичный контракт значений (см. WorkerPageContract)"
    }
    WorkerPageContract {
        str role "Роль: collection | http | queue_worker"
        str command "Команда (пакет переименован в fl_parsing для мониторов)"
        str module "Имя модуля"
        int requests "Счётчик запросов"
        int request_errors "Счётчик ошибок запросов"
        int task_errors "Счётчик ошибок заданий"
        int bytes "Счётчик байт"
        int saves "Счётчик сохранений"
        int | None saved_records "Число сохранённых записей"
        int semantic_version "Версия контракта (upwork: 1)"
        list last_errors "Последние ошибки (до 5)"
        dict | None last_save "Последнее сохранение"
        object | None cycle "Цикл"
        object | None wait "Ожидание"
        object | None page_context "Безопасная проекция URL страницы"
        str | None task_kind "Тип задания"
        int | None task_id "Id задания"
        int | None attempt "Номер попытки"
        str operation "Операция (collect_page)"
        int | None http_status "HTTP-статус"
        object | None effective_page "Эффективный URL страницы"
        dict | None check "Последняя проверка"
        list checks "Последние проверки (до 8)"
        int | None response_bytes "Размер ответа"
        int | None parsed_records "Число разобранных записей"
        int | None discovered_requests "Число обнаруженных запросов"
        str stage "Стадия"
        int queue_pending "Счётчик задач в статусе pending"
        int queue_running "Счётчик задач в статусе running"
        int queue_done "Счётчик задач в статусе done"
        int queue_failed "Счётчик задач в статусе failed"
    }
    Modules {
        string fl_curiosity.freelancehunt
        string fl_curiosity.fiverr.pipeline
        string fl_curiosity.fiverr.bulk_details
        string fl_curiosity.fiverr.search
        string fl_curiosity.fiverr.gig_loader
        string fl_curiosity.fiverr.gig_writer
        string fl_curiosity.upwork.upwork
        string fl_curiosity.upwork.details
        string fl_curiosity.upwork.watch
    }
```

---

## Справочник сущностей и полей

### ParseError

**Вид:** класс · **Источник:** `model.py`

Базовое исключение разбора: ответ площадки не удовлетворяет её контракту данных. Наследует ValueError.


### Record

**Вид:** dataclass · **Источник:** `model.py`

Одна запись (карточка/деталь) площадки, извлекаемая из ответа.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `str` |  | Уникальный идентификатор записи площадки (record_id) |
| kind | `str` |  | Тип/категория записи (listing, detail, …) |
| title | `str` |  | Заголовок записи |
| url | `str` |  | URL записи |
| description | `str` | DEFAULT '' | Описание/текст записи |
| published_at | `str \| None` | DEFAULT None | Время публикации (nullable) |
| data | `dict` | DEFAULT {} (default_factory=dict) | Произвольные данные записи |

### Request

**Вид:** dataclass · **Источник:** `model.py`

Запрос на последующее извлечение (пагинация/детали), обнаруженный на странице.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| url | `str` |  | URL запроса |
| kind | `str` | DEFAULT 'listing' | Тип запроса (listing, detail) |

### Page

**Вид:** dataclass · **Источник:** `model.py`

Результат чистого разбора одной страницы: записи и последующие запросы.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| records | `list[Record]` |  | Записи страницы |
| followups | `list[Request]` |  | Обнаруженные последующие запросы |
| complete | `bool` | DEFAULT True | Признак полноты разбора страницы |

### collector_schema

**Вид:** таблица (SQLite) · **Источник:** `store.py`

Служебная таблица версии схемы коллектора. Инициализируется значением 2 (INSERT INTO collector_schema VALUES(2)).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| version | `INTEGER` | NOT NULL | Версия схемы коллектора |

### runs

**Вид:** таблица (SQLite) · **Источник:** `store.py`

Запуски сбора (run). Индексы: run_source ON runs(platform,source,mode,started_at).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `TEXT` | PRIMARY KEY | UUID запуска |
| platform | `TEXT` | NOT NULL | Имя площадки |
| source | `TEXT` | NOT NULL | Стартовый URL/источник запуска |
| started_at | `REAL` | NOT NULL | Время старта (unix epoch) |
| updated_at | `REAL` | NOT NULL | Время последнего обновления |
| status | `TEXT` | NOT NULL | Статус запуска (running, complete, pending) |
| mode | `TEXT` | NOT NULL CHECK(mode IN ('live','replay')) | Режим: live или replay |
| scope | `TEXT` | NOT NULL | Объём сбора (full, discovery, detail); миграция v1→v2 добавляет DEFAULT 'full' |

### tasks

**Вид:** таблица (SQLite) · **Источник:** `store.py`

Задания очереди сбора. kind в коде ограничен ('listing','detail'). Индексы: task_queue ON tasks(run_id,status,ready_at,id).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `INTEGER` | PRIMARY KEY | Автоинкрементный id задания |
| run_id | `TEXT` | NOT NULL FK→runs.id (REFERENCES runs(id)) | Ссылка на запуск |
| url | `TEXT` | NOT NULL | URL задания |
| kind | `TEXT` | NOT NULL | Тип задания (listing, detail) |
| status | `TEXT` | NOT NULL DEFAULT 'pending' | Статус (pending, running, done, failed; failed = страницы нет, HTTP 404/410) |
| attempts | `INTEGER` | NOT NULL DEFAULT 0 | Число попыток |
| ready_at | `REAL` | NOT NULL DEFAULT 0 | Время готовности (unix epoch) |
| owner | `TEXT` |  | Кто взял задание (id работника) |
| error | `TEXT` |  | Текст ошибки (обрезан до 500 символов) |
| _(составное ограничение)_ | — | `UNIQUE(run_id,url,kind)` | — |

### responses

**Вид:** таблица (SQLite) · **Источник:** `store.py`

Сырые HTTP-ответы заданий (тело и метаданные).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| task_id | `INTEGER` | PRIMARY KEY FK→tasks.id (REFERENCES tasks(id)) | Id задания (один ответ на задание) |
| fetched_at | `REAL` | NOT NULL | Время получения ответа |
| status_code | `INTEGER` | NOT NULL | HTTP-код |
| sha256 | `TEXT` | NOT NULL | SHA-256 хеш тела |
| body | `BLOB` | NOT NULL | Сырое тело ответа |

### records

**Вид:** таблица (SQLite) · **Источник:** `store.py`

Дедуплицированные записи площадки по составному ключу (platform,kind,record_id).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| platform | `TEXT` | NOT NULL | Имя площадки |
| kind | `TEXT` | NOT NULL | Тип записи |
| record_id | `TEXT` | NOT NULL | Идентификатор записи |
| title | `TEXT` | NOT NULL | Заголовок |
| url | `TEXT` | NOT NULL | URL |
| description | `TEXT` | NOT NULL | Описание |
| published_at | `TEXT` |  | Время публикации (nullable, текст) |
| first_seen_at | `REAL` | NOT NULL | Время первого наблюдения |
| last_seen_at | `REAL` | NOT NULL | Время последнего наблюдения |
| data_json | `TEXT` | NOT NULL | Полный снимок записи в JSON |
| _(составное ограничение)_ | — | `PRIMARY KEY(platform,kind,record_id)` | — |

### observations

**Вид:** таблица (SQLite) · **Источник:** `store.py`

Наблюдения записей в конкретных заданиях (снимок на момент задания).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| task_id | `INTEGER` | NOT NULL FK→tasks.id (REFERENCES tasks(id)) | Id задания |
| platform | `TEXT` | NOT NULL | Площадка |
| kind | `TEXT` | NOT NULL | Тип записи |
| record_id | `TEXT` | NOT NULL | Id записи |
| data_json | `TEXT` | NOT NULL | Снимок записи на момент задания |
| _(составное ограничение)_ | — | `PRIMARY KEY(task_id,platform,kind,record_id)` | — |

### LostClaim

**Вид:** класс · **Источник:** `store.py`

Исключение: lease задания истёк или перешёл другому работнику. Наследует RuntimeError.


### Store

**Вид:** класс · **Источник:** `store.py`

Владелец SQLite-базы коллектора: открывает/инициализирует схему, транзакционно выдаёт задания (claim/release, reset_running при старте) и сохраняет ответы, записи и наблюдения.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| path | `pathlib.Path` |  | Путь к файлу БД |
| db | `sqlite3.Connection` |  | Открытое соединение (row_factory=sqlite3.Row, foreign_keys=ON, journal_mode=WAL, synchronous=FULL) |

### Response

**Вид:** dataclass · **Источник:** `gateway.py`

Ответ сайта, полученный у шлюза: то, что адаптер сайта отдаёт сборщику. `header(name)` читает заголовок без учёта регистра.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| status | `int` |  | HTTP-код ответа сайта |
| url | `str` |  | Итоговый URL после переходов |
| body | `bytes` |  | Тело ответа |
| headers | `dict` | DEFAULT {} | Заголовки ответа |
| route | `str \| None` | DEFAULT None | Маршрут шлюза, только для отчёта |
| replaced | `bool` | DEFAULT False | Сессия ключа сменилась (после 429, CAPTCHA или блока): цепочка, зависящая от cookies прошлых шагов, начинается заново |

### GatewayBusy

**Вид:** класс · **Источник:** `gateway.py`

Исход `unavailable` (HTTP 503 или шлюз не отвечает): шлюзу сейчас нечем сделать запрос (остановка, пул занят, `rate_limited`, нет маршрута). Задание ждёт `retry_after` шлюза без траты попытки. Наследует Exception.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| code | `str` |  | Код шлюза (`pool_busy`, `rate_limited`, `gateway_unavailable`, …) |
| retry_after_seconds | `float` | DEFAULT 60 | `retry_after` шлюза; без него — 60 с |

### HTTPFailure

**Вид:** класс · **Источник:** `gateway.py`

Ответ сайта не 2xx или исход `failed` шлюза (502 `request_failed:*`, `attempts_exhausted`: страница ждёт повтора); ответ сайта сохраняется для отчёта. Наследует Exception.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| message | `str` |  | Фиксированная причина (`HTTP 403`, `Gateway: attempts_exhausted`, …) |
| body | `bytes \| None` | DEFAULT None | Тело ответа |
| status_code | `int \| None` | DEFAULT None | HTTP-код |
| headers | `dict \| None` | DEFAULT None | Заголовки ответа |

### GatewayRejected

**Вид:** класс · **Источник:** `gateway.py`

Исход `failed` с HTTP 400: ошибка в нашем запросе (запрещённый заголовок, неизвестный сайт); повтор не поможет, нужно исправить адаптер. Наследует HTTPFailure.

### SiteAdapter

**Вид:** контракт / interface · **Источник:** `<площадка>/fetch.py`

Адаптер сайта (ADR-0010): знает хосты, API, заголовки и докачку медиа своей площадки и спрашивает шлюз через `gateway.fetch(url, headers=...)` (или заглушку `session_proxy` для yt-dlp). Сборщики получают от него только `get(url) -> Response`; Fiverr добавляет `media(url)`, Freelancehunt — `reviews`, `file`, `youtube`.

### Acquisition

**Вид:** класс · **Источник:** `runner.py`

Один полученный/разобранный ответ, удерживаемый до коммита владельцем очереди.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| body | `bytes \| None` | DEFAULT None | Тело ответа |
| status | `int` | DEFAULT 0 | HTTP-код |
| page | `Page \| None` | DEFAULT None | Разобранная страница |
| error | `Exception \| None` | DEFAULT None | Ошибка получения/разбора |

### AdmissionStopped

**Вид:** класс · **Источник:** `parallel.py`

Исключение остановки допуска в параллельной очереди. Наследует Exception.


### FetchPool

**Вид:** класс · **Источник:** `parallel.py`

Пул ограниченных работников над общей очередью с одним транзакционным писателем; работник берёт страницу у адаптера сайта и разбирает её.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| inputs | `list[queue.Queue]` |  | Входные очереди (по одной на работника) |
| results | `queue.Queue` |  | Очередь результатов |
| threads | `list[threading.Thread]` |  | Потоки работников |
| get | `callable` |  | `get(url) -> Response` адаптера сайта |
| stop | `threading.Event` |  | Событие остановки |
| parent | `Observation \| None` | DEFAULT None | Родительское телеметрическое наблюдение |

### IncompleteFile

**Вид:** класс · **Источник:** `files.py`

Ошибка неполного файла, общая для HTTP и исторического браузерного захвата. Наследует ValueError.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| message | `str` |  | Сообщение |
| details | `dict` | DEFAULT {} | Детали ошибки |

### Paths

**Вид:** контракт / interface · **Источник:** `paths.py`

Централизованные пути выполнения fl-curiosity: служебные файлы под DATA_DIR (FL_CURIOSITY_DATA_DIR), базы результатов в корне earnings (FL_CURIOSITY_RESULTS_DIR).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| REPO_ROOT | `pathlib.Path` |  | Корень репозитория (parent файла paths.py) |
| DATA_DIR | `pathlib.Path` |  | Каталог данных (FL_CURIOSITY_DATA_DIR или REPO_ROOT/data) |
| FIVERR_DATA | `pathlib.Path` |  | DATA_DIR/fiverr |
| FREELANCEHUNT_DATA | `pathlib.Path` |  | DATA_DIR/freelancehunt |
| UPWORK_DATA | `pathlib.Path` |  | DATA_DIR/upwork |
| DEV_TOOLS | `pathlib.Path` |  | DATA_DIR/dev-tools |
| TMP_DIR | `pathlib.Path` |  | DATA_DIR/tmp |
| RESULTS_DIR | `pathlib.Path` |  | Корень результатов (FL_CURIOSITY_RESULTS_DIR или earnings_root()) |
| SHARED_DB | `pathlib.Path` |  | RESULTS_DIR/marketplaces.sqlite |
| FREELANCEHUNT_DB | `pathlib.Path` |  | RESULTS_DIR/freelancehunt.sqlite (v1, append-only) |
| FREELANCEHUNT_V2_DB | `pathlib.Path` |  | RESULTS_DIR/freelancehunt-v2.sqlite (v2, по id площадки) |
| FREELANCEHUNT_V2_WATCH | `pathlib.Path` |  | FREELANCEHUNT_DATA/v2 |
| UPWORK_ORDERS_DB | `pathlib.Path` |  | RESULTS_DIR/upwork-orders.sqlite |
| UPWORK_DETAILS_DB | `pathlib.Path` |  | RESULTS_DIR/upwork-project-details.sqlite |
| UPWORK_CATALOGUE_DB | `pathlib.Path` |  | RESULTS_DIR/upwork-catalogue.sqlite |
| UPWORK_API_DB | `pathlib.Path` |  | RESULTS_DIR/upwork-api.sqlite |
| FIVERR_DB | `pathlib.Path` |  | RESULTS_DIR/fiverr.sqlite |
| FIVERR_CATALOGUE_DB | `pathlib.Path` |  | RESULTS_DIR/fiverr-catalogue.sqlite |
| FREELANCEHUNT_API_DB | `pathlib.Path` |  | RESULTS_DIR/freelancehunt-api.sqlite |

### Observation

**Вид:** класс · **Источник:** `telemetry.py`

Телеметрическое наблюдение работника/страницы: безопасная публичная проекция счётчиков и контекста. Поля контракта хранятся в values.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| worker_name | `str` | DEFAULT 'collector' | Имя работника |
| parent | `Observation \| None` | DEFAULT None | Родительское наблюдение (агрегация счётчиков) |
| publisher | `object` |  | Публикатор SDK (Reporter) |
| project | `str` |  | Проект/площадка |
| lock | `threading.RLock` |  | Замок значений |
| values | `dict` |  | Публичный контракт значений (см. WorkerPageContract) |

### WorkerPageContract

**Вид:** контракт / interface · **Источник:** `telemetry.py`

Публичные поля работника/страницы, покидающие парсер (безопасная проекция; только явные ограниченные проекции, без сырых ответов/credentials).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| role | `str` | DEFAULT 'collection' | Роль: collection \| http \| queue_worker |
| command | `str` |  | Команда (пакет переименован в fl_parsing для мониторов) |
| module | `str` |  | Имя модуля |
| requests | `int` | DEFAULT 0 | Счётчик запросов |
| request_errors | `int` | DEFAULT 0 | Счётчик ошибок запросов |
| task_errors | `int` | DEFAULT 0 | Счётчик ошибок заданий |
| bytes | `int` | DEFAULT 0 | Счётчик байт |
| saves | `int` | DEFAULT 0 | Счётчик сохранений |
| saved_records | `int \| None` | DEFAULT None | Число сохранённых записей |
| semantic_version | `int` |  | Версия контракта (upwork: 1) |
| last_errors | `list` | DEFAULT [] | Последние ошибки (до 5) |
| last_save | `dict \| None` | DEFAULT None | Последнее сохранение |
| cycle | `object \| None` | DEFAULT None | Цикл |
| wait | `object \| None` | DEFAULT None | Ожидание |
| page_context | `object \| None` |  | Безопасная проекция URL страницы |
| task_kind | `str \| None` |  | Тип задания |
| task_id | `int \| None` |  | Id задания |
| attempt | `int \| None` |  | Номер попытки |
| operation | `str` |  | Операция (collect_page) |
| http_status | `int \| None` |  | HTTP-статус |
| effective_page | `object \| None` |  | Эффективный URL страницы |
| check | `dict \| None` |  | Последняя проверка |
| checks | `list` | DEFAULT [] | Последние проверки (до 8) |
| response_bytes | `int \| None` |  | Размер ответа |
| parsed_records | `int \| None` |  | Число разобранных записей |
| discovered_requests | `int \| None` |  | Число обнаруженных запросов |
| stage | `str` |  | Стадия |
| queue_pending | `int` |  | Счётчик задач в статусе pending |
| queue_running | `int` |  | Счётчик задач в статусе running |
| queue_done | `int` |  | Счётчик задач в статусе done |
| queue_failed | `int` |  | Счётчик задач в статусе failed |

### Modules

**Вид:** enum / классификатор · **Источник:** `monitored.py`

Отображение модулей парсеров на проект для запуска существующего CLI с мониторингом: fl_curiosity.freelancehunt→freelancehunt; fl_curiosity.fiverr.*→fiverr; fl_curiosity.upwork.*→upwork.

Значения: `fl_curiosity.freelancehunt`, `fl_curiosity.fiverr.pipeline`, `fl_curiosity.fiverr.bulk_details`, `fl_curiosity.fiverr.search`, `fl_curiosity.fiverr.gig_loader`, `fl_curiosity.fiverr.gig_writer`, `fl_curiosity.upwork.upwork`, `fl_curiosity.upwork.details`, `fl_curiosity.upwork.watch`
