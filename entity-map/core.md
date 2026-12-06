# Карта сущностей — Ядро коллектора

> Ручная карта (DeepSeek, 05.12.2026), не генерируется и может отставать от кода. Карты площадок генерирует `entity_map.py`.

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
    GatewayClient ||--o{ GatewaySession : "create_session/close_session"
    GatewayClient ||--o{ GatewayCheckResult : "check_session"
    GatewayClient ||--o{ GatewayFetchPage : "fetch"
    GatewayCheckResult ||--|| GatewaySession : "session"
    HubTransport ||--|| GatewayClient : "gateway"
    HubTransport ||--|| GatewaySession : "gateway_session"
    Acquisition ||--|| Page : "page"
    FetchPool ||--o{ Acquisition : "results"
    Observation ||--|| WorkerPageContract : "values"
    BufferedResponse ||--|| ParserFailure : "parser_failure"
    ParseError
    BlockedError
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
        TEXT status "Статус запуска (running, complete, failed, blocked, pending)"
        TEXT mode "Режим: live или replay"
        TEXT scope "Объём сбора (full, discovery, detail); миграция v1→v2 добавляет DEFAULT 'full'"
    }
    tasks {
        INTEGER id PK "Автоинкрементный id задания"
        TEXT run_id FK "Ссылка на запуск"
        TEXT url "URL задания"
        TEXT kind "Тип задания (listing, detail)"
        TEXT status "Статус (pending, running, done, failed, blocked)"
        INTEGER attempts "Число попыток"
        REAL ready_at "Время готовности (unix epoch)"
        TEXT owner "Владелец lease (id работника)"
        REAL lease_until "Срок истечения lease"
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
    SITE_DOMAINS {
        string fiverr
        string upwork
        string freelancehunt
    }
    RouteMaintenanceTimeout {
        str code "Классификатор причины (hub_maintenance)"
    }
    GatewayError {
        int status "HTTP-статус"
        str code "Код ошибки шлюза"
        bool retryable "Признак повторяемости (по умолчанию status in (429,502,503,504))"
    }
    GatewayClient {
        str api_url "Базовый URL шлюза (api_url | REQUEST_GATEWAY_URL | DEFAULT_GATEWAY_URL 'http://127.0.0.1:18890')"
        int timeout "Таймаут запросов"
        urllib.request.OpenerDirector opener "HTTP-опенер без прокси (ProxyHandler({}))"
    }
    GatewaySession {
        str session_id "Идентификатор сессии"
        str proxy_url "URL локального прокси маршрута"
        str | None route "Имя провайдера/маршрута"
        float | str | None expires_at "Время истечения сессии"
        str | None exit_ip "Выходной IP маршрута"
        bool | None solved_at_issue "Признак решённого challenge при выдаче сессии"
        str site "Имя площадки (вход create_session)"
        int ttl_seconds "Время жизни (вход create_session, ограничено 600..3600)"
        list[str] domains "Дополнительные домены (вход create_session)"
    }
    GatewayCheckResult {
        str action "Действие: continue | replaced | closed"
        str | None reason "Причина (например 'solved')"
        dict | None session "Замещающая сессия при action=replaced"
        str | None error "Код ошибки при action=closed"
        bool retryable "Признак повторяемости при закрытии"
    }
    GatewayFetchPage {
        str | None content_base64 "Тело в base64"
        bytes content "Декодированное бинарное тело"
        str | None text "Текст тела (альтернатива content)"
        int status "HTTP-статус"
        dict headers "Заголовки ответа"
        str url "Эффективный URL"
        str | None route "Имя маршрута"
        str | None exit_ip "Выходной IP"
        bool | None solved "Признак решения challenge"
    }
    HubMaintenance {
        int retry_after_seconds "Задержка перед повтором"
        str reason "Стабильная причина для вызывающих из очереди"
        str | None detail "Конкретная причина (detail), reason остаётся стабильной"
    }
    HubLeaseUnavailable {
        str reason "Причина"
    }
    HTTPFailure {
        str message "Сообщение"
        bytes | None body "Тело ответа"
        int status_code "HTTP-код (0 — ответа не было)"
        bool blocked "Признак блокировки"
        bool permanent "Признак необратимой ошибки"
    }
    HubTransport {
        tuple[str, ...] domains "Разрешённые домены площадки (allowlist)"
        int ttl_seconds "Время жизни lease (60..3600)"
        str provider "Провайдер"
        int timeout "Таймаут запроса"
        int max_body_bytes "Лимит размера тела (16 МБ)"
        dict last_headers "Заголовки последнего ответа"
        object | None solver "Solver (опционально)"
        bool solve_challenges "Флаг решения challenge"
        str | None site "Имя площадки шлюза (site | site_for_domains(domains))"
        bool use_session "Использовать сессию вместо /v1/fetch"
        object | None hub "Инъектированный Hub (только legacy test double)"
        GatewayClient | None gateway "Клиент шлюза"
        dict | None gateway_session "Активная сессия шлюза"
        dict | None route "Активный маршрут/lease"
        curl_cffi.requests.Session | None http "HTTP-сессия curl_cffi"
        float deadline "Монотонный дедлайн lease"
        int solves "Число решённых challenge"
        bool solved "Признак решения"
        int claim_seconds "Длительность claim (600 при solver, иначе 120)"
        int maintenance_wait_seconds "Ожидание обслуживания Hub"
        object | None _challenge_response "Отложенный ответ challenge"
        object | None _challenge_headers "Отложенные заголовки challenge"
    }
    RETRYABLE_CHALLENGES {
        string Browser challenge
        string Not enough lease lifetime for solver
        string Solver failed: ResourceSessionError before submission
        string Solver failed: SolverError: ERROR_CAPTCHA_UNSOLVABLE
        string Solver failed: SolverError: ERROR_NO_SLOT_AVAILABLE
        string Solver failed: SolverError: ERROR_PROXY_CONNECTION_FAILED
        string Solver route network failure
    }
    BINARY_MEDIA_TYPES {
        string image/
        string video/
        string audio/
        string application/pdf
        string application/octet-stream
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
        callable factory "Фабрика транспортов"
        float pause "Пауза между запросами"
        callable | None before_request "Хук перед запросом"
        threading.Event stop "Событие остановки"
        threading.Lock gate "Замок допуска"
        float | None last_start "Время последнего старта"
        int solves "Счётчик решённых challenge"
        int used "Счётчик использованных транспортов"
        list close_errors "Ошибки закрытия транспортов"
        Observation | None parent "Родительское телеметрическое наблюдение"
        bool halted_by_error "Флаг остановки по ошибке"
        bool halt_on_error "Останавливать допуск при ошибке"
        bool recycle_on_error "Пересоздавать транспорт при ошибке"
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
        int queue_blocked "Счётчик задач в статусе blocked"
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
    ProxyOptions {
        str server "http://127.0.0.1:PORT"
        str username "Имя пользователя прокси (url-decoded)"
        str password "Пароль прокси (url-decoded)"
    }
    BufferedResponse {
        int status_code "HTTP-код"
        str url "Эффективный URL"
        str encoding "Кодировка"
        dict headers "Заголовки ответа"
        bytes content "Тело ответа"
        dict | None parser_failure "Ошибка разбора при HTTPFailure (см. ParserFailure)"
    }
    ParserFailure {
        str type "Тип ошибки"
        int status_code "HTTP-код"
        bool blocked "Признак блокировки"
        bool permanent "Признак необратимой ошибки"
    }
```

---

## Справочник сущностей и полей

### ParseError

**Вид:** класс · **Источник:** `model.py`

Базовое исключение разбора: ответ площадки не удовлетворяет её контракту данных. Наследует ValueError.


### BlockedError

**Вид:** класс · **Источник:** `model.py`

Исключение недоступности: challenge/CAPTCHA или стена аутентификации требуют вмешательства. Наследует ParseError.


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
| status | `TEXT` | NOT NULL | Статус запуска (running, complete, failed, blocked, pending) |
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
| status | `TEXT` | NOT NULL DEFAULT 'pending' | Статус (pending, running, done, failed, blocked) |
| attempts | `INTEGER` | NOT NULL DEFAULT 0 | Число попыток |
| ready_at | `REAL` | NOT NULL DEFAULT 0 | Время готовности (unix epoch) |
| owner | `TEXT` |  | Владелец lease (id работника) |
| lease_until | `REAL` |  | Срок истечения lease |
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

Владелец SQLite-базы коллектора: открывает/инициализирует схему, транзакционно выдаёт задания (claim/renew/release) и сохраняет ответы, записи и наблюдения.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| path | `pathlib.Path` |  | Путь к файлу БД |
| db | `sqlite3.Connection` |  | Открытое соединение (row_factory=sqlite3.Row, foreign_keys=ON, journal_mode=WAL, synchronous=FULL) |

### SITE_DOMAINS

**Вид:** enum / классификатор · **Источник:** `gateway.py`

Классификатор базовых доменов площадок для Request Gateway: fiverr → (www.fiverr.com, fiverr.com); upwork → (www.upwork.com, upwork.com); freelancehunt → (freelancehunt.com).

Значения: `fiverr`, `upwork`, `freelancehunt`


### RouteMaintenanceTimeout

**Вид:** класс · **Источник:** `gateway.py`

Отсрочка до запроса при временной недоступности шлюза/бэкенда. Наследует TimeoutError.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| code | `str` | DEFAULT 'hub_maintenance' | Классификатор причины (hub_maintenance) |

### GatewayError

**Вид:** класс · **Источник:** `gateway.py`

Структурированная HTTP-ошибка API Request Gateway. Наследует RuntimeError.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| status | `int` |  | HTTP-статус |
| code | `str` |  | Код ошибки шлюза |
| retryable | `bool` |  | Признак повторяемости (по умолчанию status in (429,502,503,504)) |

### GatewayClient

**Вид:** класс · **Источник:** `gateway.py`

HTTP-клиент Request Gateway и Session Service (127.0.0.1:18890).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| api_url | `str` |  | Базовый URL шлюза (api_url \| REQUEST_GATEWAY_URL \| DEFAULT_GATEWAY_URL 'http://127.0.0.1:18890') |
| timeout | `int` | DEFAULT 600 | Таймаут запросов |
| opener | `urllib.request.OpenerDirector` |  | HTTP-опенер без прокси (ProxyHandler({})) |

### GatewaySession

**Вид:** контракт / interface · **Источник:** `gateway.py`

Контракт ответа шлюза: сессия (create_session, поле session в check_session/close_session).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| session_id | `str` |  | Идентификатор сессии |
| proxy_url | `str` |  | URL локального прокси маршрута |
| route | `str \| None` |  | Имя провайдера/маршрута |
| expires_at | `float \| str \| None` |  | Время истечения сессии |
| exit_ip | `str \| None` |  | Выходной IP маршрута |
| solved_at_issue | `bool \| None` |  | Признак решённого challenge при выдаче сессии |
| site | `str` |  | Имя площадки (вход create_session) |
| ttl_seconds | `int` |  | Время жизни (вход create_session, ограничено 600..3600) |
| domains | `list[str]` |  | Дополнительные домены (вход create_session) |

### GatewayCheckResult

**Вид:** контракт / interface · **Источник:** `gateway.py`

Контракт ответа POST /v1/sessions/{id}/check.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| action | `str` |  | Действие: continue \| replaced \| closed |
| reason | `str \| None` |  | Причина (например 'solved') |
| session | `dict \| None` |  | Замещающая сессия при action=replaced |
| error | `str \| None` |  | Код ошибки при action=closed |
| retryable | `bool` |  | Признак повторяемости при закрытии |

### GatewayFetchPage

**Вид:** контракт / interface · **Источник:** `gateway.py`

Контракт ответа GET /v1/fetch.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| content_base64 | `str \| None` |  | Тело в base64 |
| content | `bytes` |  | Декодированное бинарное тело |
| text | `str \| None` |  | Текст тела (альтернатива content) |
| status | `int` |  | HTTP-статус |
| headers | `dict` |  | Заголовки ответа |
| url | `str` |  | Эффективный URL |
| route | `str \| None` |  | Имя маршрута |
| exit_ip | `str \| None` |  | Выходной IP |
| solved | `bool \| None` |  | Признак решения challenge |

### HubMaintenance

**Вид:** класс · **Источник:** `transport.py`

Отсрочка до получения ресурса: нет lease, GET ресурса или отправки в solver. Наследует TimeoutError.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| retry_after_seconds | `int` | DEFAULT 5 | Задержка перед повтором |
| reason | `str` | DEFAULT 'hub_maintenance' | Стабильная причина для вызывающих из очереди |
| detail | `str \| None` |  | Конкретная причина (detail), reason остаётся стабильной |

### HubLeaseUnavailable

**Вид:** класс · **Источник:** `transport.py`

Явный известный отказ API без выжившей lease или запроса ресурса. Наследует HubMaintenance.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| reason | `str` | DEFAULT 'hub_lease_temporarily_unavailable' | Причина |

### HTTPFailure

**Вид:** класс · **Источник:** `transport.py`

Ошибка HTTP-запроса коллектора. Наследует RuntimeError.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| message | `str` |  | Сообщение |
| body | `bytes \| None` | DEFAULT None | Тело ответа |
| status_code | `int` | DEFAULT 0 | HTTP-код (0 — ответа не было) |
| blocked | `bool` | DEFAULT False | Признак блокировки |
| permanent | `bool` | DEFAULT False | Признак необратимой ошибки |

### HubTransport

**Вид:** класс · **Источник:** `transport.py`

HTTP-транспорт коллектора исключительно через Request Gateway (127.0.0.1:18890); без прямого Hub и без прямого fallback.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| domains | `tuple[str, ...]` |  | Разрешённые домены площадки (allowlist) |
| ttl_seconds | `int` |  | Время жизни lease (60..3600) |
| provider | `str` | DEFAULT 'auto' | Провайдер |
| timeout | `int` | DEFAULT 35 | Таймаут запроса |
| max_body_bytes | `int` | DEFAULT 16777216 | Лимит размера тела (16 МБ) |
| last_headers | `dict` | DEFAULT {} | Заголовки последнего ответа |
| solver | `object \| None` | DEFAULT None | Solver (опционально) |
| solve_challenges | `bool` |  | Флаг решения challenge |
| site | `str \| None` |  | Имя площадки шлюза (site \| site_for_domains(domains)) |
| use_session | `bool` | DEFAULT False | Использовать сессию вместо /v1/fetch |
| hub | `object \| None` | DEFAULT None | Инъектированный Hub (только legacy test double) |
| gateway | `GatewayClient \| None` | DEFAULT None | Клиент шлюза |
| gateway_session | `dict \| None` | DEFAULT None | Активная сессия шлюза |
| route | `dict \| None` | DEFAULT None | Активный маршрут/lease |
| http | `curl_cffi.requests.Session \| None` | DEFAULT None | HTTP-сессия curl_cffi |
| deadline | `float` | DEFAULT 0 | Монотонный дедлайн lease |
| solves | `int` | DEFAULT 0 | Число решённых challenge |
| solved | `bool` | DEFAULT False | Признак решения |
| claim_seconds | `int` |  | Длительность claim (600 при solver, иначе 120) |
| maintenance_wait_seconds | `int` | DEFAULT 600 | Ожидание обслуживания Hub |
| _challenge_response | `object \| None` | DEFAULT None | Отложенный ответ challenge |
| _challenge_headers | `object \| None` | DEFAULT None | Отложенные заголовки challenge |

### RETRYABLE_CHALLENGES

**Вид:** enum / классификатор · **Источник:** `transport.py`

Классификатор повторяемых исходов challenge: известные завершённые исходы или preflight-отказ до оплаченной отправки. Неизвестные исходы solver/оплаты в этот набор не входят.

Значения: `Browser challenge`, `Not enough lease lifetime for solver`, `Solver failed: ResourceSessionError before submission`, `Solver failed: SolverError: ERROR_CAPTCHA_UNSOLVABLE`, `Solver failed: SolverError: ERROR_NO_SLOT_AVAILABLE`, `Solver failed: SolverError: ERROR_PROXY_CONNECTION_FAILED`, `Solver route network failure`


### BINARY_MEDIA_TYPES

**Вид:** enum / классификатор · **Источник:** `transport.py`

Классификатор префиксов Content-Type бинарных медиа: такой ответ не классифицируется как защита (challenge/blocked).

Значения: `image/`, `video/`, `audio/`, `application/pdf`, `application/octet-stream`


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

Пул ограниченных HTTP-работников над общей очередью с одним транзакционным писателем.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| inputs | `list[queue.Queue]` |  | Входные очереди (по одной на работника) |
| results | `queue.Queue` |  | Очередь результатов |
| threads | `list[threading.Thread]` |  | Потоки работников |
| factory | `callable` |  | Фабрика транспортов |
| pause | `float` |  | Пауза между запросами |
| before_request | `callable \| None` |  | Хук перед запросом |
| stop | `threading.Event` |  | Событие остановки |
| gate | `threading.Lock` |  | Замок допуска |
| last_start | `float \| None` | DEFAULT None | Время последнего старта |
| solves | `int` | DEFAULT 0 | Счётчик решённых challenge |
| used | `int` | DEFAULT 0 | Счётчик использованных транспортов |
| close_errors | `list` | DEFAULT [] | Ошибки закрытия транспортов |
| parent | `Observation \| None` | DEFAULT None | Родительское телеметрическое наблюдение |
| halted_by_error | `bool` | DEFAULT False | Флаг остановки по ошибке |
| halt_on_error | `bool` | DEFAULT True | Останавливать допуск при ошибке |
| recycle_on_error | `bool` | DEFAULT False | Пересоздавать транспорт при ошибке |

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
| queue_blocked | `int` |  | Счётчик задач в статусе blocked |

### Modules

**Вид:** enum / классификатор · **Источник:** `monitored.py`

Отображение модулей парсеров на проект для запуска существующего CLI с мониторингом: fl_curiosity.freelancehunt→freelancehunt; fl_curiosity.fiverr.*→fiverr; fl_curiosity.upwork.*→upwork.

Значения: `fl_curiosity.freelancehunt`, `fl_curiosity.fiverr.pipeline`, `fl_curiosity.fiverr.bulk_details`, `fl_curiosity.fiverr.search`, `fl_curiosity.fiverr.gig_loader`, `fl_curiosity.fiverr.gig_writer`, `fl_curiosity.upwork.upwork`, `fl_curiosity.upwork.details`, `fl_curiosity.upwork.watch`


### ProxyOptions

**Вид:** контракт / interface · **Источник:** `network.py`

Контракт опций прокси, извлекаемых из маршрута lease (network.proxy_options).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| server | `str` |  | http://127.0.0.1:PORT |
| username | `str` |  | Имя пользователя прокси (url-decoded) |
| password | `str` |  | Пароль прокси (url-decoded) |

### BufferedResponse

**Вид:** контракт / interface · **Источник:** `network.py`

Буферизованный ответ requests.Response, совместимый с интерфейсами восстановленных стадий (network.get).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| status_code | `int` |  | HTTP-код |
| url | `str` |  | Эффективный URL |
| encoding | `str` | DEFAULT 'utf-8' | Кодировка |
| headers | `dict` |  | Заголовки ответа |
| content | `bytes` |  | Тело ответа |
| parser_failure | `dict \| None` | DEFAULT None | Ошибка разбора при HTTPFailure (см. ParserFailure) |

### ParserFailure

**Вид:** контракт / interface · **Источник:** `network.py`

Контракт parser_failure на ответе network.get при HTTPFailure.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| type | `str` | DEFAULT 'HTTPFailure' | Тип ошибки |
| status_code | `int` |  | HTTP-код |
| blocked | `bool` |  | Признак блокировки |
| permanent | `bool` |  | Признак необратимой ошибки |

