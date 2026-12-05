# Карта сущностей — Freelancehunt

Полная схема: все сущности, поля с типами и ограничениями, связи с кардинальностью. Рендерится в Mermaid на GitHub/GitLab/VS Code.

## Диаграмма связей

```mermaid
erDiagram
    projects ||--o{ project_snapshots : "project_id"
    projects ||--o{ bids : "project_id"
    projects ||--o{ project_employers : "project_id"
    projects ||--o{ project_categories : "project_id"
    projects ||--o{ works : "works.project_id"
    projects ||--o{ attachments : "owner_kind='project', owner_key=project_id"
    project_snapshots }o--|| projects : "project_id"
    freelancers ||--o{ freelancer_snapshots : "login"
    freelancers ||--o{ bids : "bids.freelancer_login"
    freelancers ||--o{ works : "works.freelancer_login"
    freelancers ||--o{ attachments : "owner_kind='freelancer', owner_key=login"
    freelancer_snapshots }o--|| freelancers : "login"
    employers ||--o{ employer_snapshots : "login"
    employers ||--o{ project_employers : "employer_login"
    employer_snapshots }o--|| employers : "login"
    login_changes }o--|| freelancers : "profile_id"
    login_changes }o--|| employers : "profile_id"
    project_employers }o--|| projects : "project_id"
    project_employers }o--|| employers : "employer_login"
    bids }o--|| projects : "project_id"
    bids }o--|| freelancers : "freelancer_login"
    bids ||--o{ bid_snapshots : "bid_id"
    bids ||--o{ attachments : "owner_kind='bid', owner_key=bid_id"
    bid_snapshots }o--|| bids : "bid_id"
    works }o--|| freelancers : "freelancer_login"
    works }o--|| projects : "project_id"
    works }o--|| bids : "bid_id"
    works ||--o{ work_snapshots : "work_id"
    works ||--o{ attachments : "owner_kind='work', owner_key=work_id"
    work_snapshots }o--|| works : "work_id"
    category_groups ||--o{ categories : "group_id"
    categories }o--|| category_groups : "group_id"
    categories }o--o{ projects : "project_categories"
    project_categories }o--|| projects : "project_id"
    project_categories }o--|| categories : "category_id"
    files ||--o{ file_urls : "sha256"
    file_urls }o--|| files : "sha256"
    attachments }o--|| file_urls : "url"
    attachments }o--|| projects : "owner_key (owner_kind='project')"
    attachments }o--|| bids : "owner_key (owner_kind='bid')"
    attachments }o--|| works : "owner_key (owner_kind='work')"
    attachments }o--|| freelancers : "owner_key (owner_kind='freelancer')"
    Entity ||--|| ProjectData : "shot/save"
    Entity ||--|| EmployerData : "shot/save"
    Entity ||--|| FreelancerData : "shot/save"
    Entity ||--|| ShowcaseData : "shot/save"
    ProjectData ||--|| projects : "project_id"
    ProjectData ||--o{ BidData : "bids.items"
    BidData ||--|| bids : "bid_id"
    EmployerData ||--|| employers : "login"
    FreelancerData ||--|| freelancers : "login"
    FreelancerData ||--o{ ShowcaseData : "portfolio.items[].source_url"
    ShowcaseData ||--|| works : "work_id"
    SaveReceipt ||--|| acquisition_receipts : "acquisition_id"
    HttpFetch ||--|| RawShot : "latest"
    projects {
        INTEGER project_id "Сайтовый идентификатор проекта (положительное целое)."
        TEXT url "Канонический HTTPS URL страницы проекта."
        TEXT title "Заголовок (name) проекта; из JSON-LD или HTML."
        TEXT description "Описание проекта; из JSON-LD или HTML."
        TEXT budget "Бюджет в текстовом виде (HTML .assignment-budget)."
        TEXT data_json "Полный распарсенный JSON проекта без списка ставок и вложений (project_content())."
        TEXT content_hash "sha256 стабильного содержимого (без observed_at) для журнала снимков."
        TEXT first_seen_at "Первое наблюдение (ISO-8601)."
        TEXT observed_at "Время последнего наблюдения страницы."
        TEXT last_seen_at "Последнее время, когда содержимое совпадало с текущим."
    }
    project_snapshots {
        INTEGER project_id FK "Идентификатор проекта."
        TEXT observed_at "Время наблюдения (часть составного ключа)."
        TEXT content_hash "sha256 содержимого на момент снимка."
        TEXT data_json "Полный JSON содержимого снимка."
        TEXT last_seen_at "Последнее время, когда содержимое совпадало с этим снимком."
    }
    freelancers {
        TEXT login "Логин профиля из URL (без языкового префикса)."
        INTEGER profile_id UK "Внутренний ID профиля; NULL, пока профиль виден только как ссылка."
        TEXT url "Канонический HTTPS URL профиля."
        TEXT name "Отображаемое имя."
        TEXT data_json "Полный распарсенный JSON профиля (NULL, если страница ещё не собрана)."
        TEXT content_hash "sha256 стабильного содержимого профиля."
        TEXT first_seen_at "Первое наблюдение."
        TEXT observed_at "Время последнего наблюдения страницы профиля (NULL для ссылки)."
        TEXT last_seen_at "Последнее время, когда содержимое совпадало."
    }
    freelancer_snapshots {
        TEXT login "Логин фрилансера (мягкая ссылка на freelancers.login, без явного FK)."
        TEXT observed_at "Время наблюдения."
        TEXT content_hash "sha256 содержимого снимка."
        TEXT data_json "Полный JSON содержимого снимка."
        TEXT last_seen_at "Последнее время совпадения."
    }
    employers {
        TEXT login "Логин профиля из URL."
        INTEGER profile_id UK "Внутренний ID профиля; NULL, пока профиль виден только как ссылка."
        TEXT url "Канонический HTTPS URL профиля."
        TEXT name "Отображаемое имя."
        TEXT data_json "Полный распарсенный JSON профиля."
        TEXT content_hash "sha256 стабильного содержимого."
        TEXT first_seen_at "Первое наблюдение."
        TEXT observed_at "Время последнего наблюдения страницы профиля."
        TEXT last_seen_at "Последнее время совпадения."
    }
    employer_snapshots {
        TEXT login "Логин работодателя (мягкая ссылка на employers.login, без явного FK)."
        TEXT observed_at "Время наблюдения."
        TEXT content_hash "sha256 содержимого снимка."
        TEXT data_json "Полный JSON содержимого снимка."
        TEXT last_seen_at "Последнее время совпадения."
    }
    login_changes {
        TEXT role "Роль профиля."
        INTEGER profile_id "Внутренний ID профиля, у которого сменился логин."
        TEXT old_login "Прежний логин."
        TEXT new_login "Новый логин."
        TEXT observed_at "Время обнаружения смены логина."
    }
    project_employers {
        INTEGER project_id FK "Идентификатор проекта."
        TEXT employer_login "Логин работодателя (ссылка на employers.login)."
        TEXT first_seen_at "Первое наблюдение связи."
        TEXT last_seen_at "Последнее наблюдение связи."
    }
    bids {
        INTEGER bid_id "Сайтовый идентификатор ставки."
        INTEGER project_id FK "Проект, к которому относится ставка."
        TEXT freelancer_login "Логин автора ставки (ссылка на freelancers.login)."
        TEXT url "URL проекта с якорем #bid-<id>."
        INTEGER amount "Сумма ставки (data-amount)."
        TEXT budget_text "Текст бюджета ставки (первая ячейка статистики)."
        INTEGER days "Срок в днях (data-days)."
        TEXT duration_text "Текст срока (вторая ячейка статистики)."
        TEXT published_at "Время публикации ставки (ISO-8601)."
        TEXT text "Текст комментария ставки."
        INTEGER rating "Рейтинг (data-rating)."
        INTEGER has_plus "Признак Plus-аккаунта (0/1, из data-hasplus)."
        TEXT positive_reviews "Текст положительных отзывов."
        TEXT negative_reviews "Текст отрицательных отзывов."
        TEXT public_text "Публичный текст ставки целиком."
        TEXT links_json "JSON массива ссылок ставки (encode(bid.links))."
        TEXT author_statistics_json "JSON статистики автора (encode(bid.author_statistics))."
        TEXT data_json "Полный распарсенный JSON ставки."
        TEXT content_hash "sha256 стабильного содержимого ставки."
        TEXT first_seen_at "Первое наблюдение."
        TEXT observed_at "Время последнего наблюдения."
        TEXT last_seen_at "Последнее время совпадения."
    }
    bid_snapshots {
        INTEGER bid_id FK "Идентификатор ставки."
        TEXT observed_at "Время наблюдения."
        TEXT content_hash "sha256 содержимого снимка."
        TEXT data_json "Полный JSON содержимого снимка."
        TEXT last_seen_at "Последнее время совпадения."
    }
    works {
        INTEGER work_id "Сайтовый идентификатор работы."
        TEXT freelancer_login "Логин автора (ссылка на freelancers.login)."
        INTEGER project_id "Связанный проект (мягкая ссылка)."
        INTEGER bid_id "Связанная ставка (мягкая ссылка)."
        TEXT title "Название работы."
        TEXT description "Описание работы."
        TEXT source_url "URL страницы работы (showcase)."
        TEXT data_json "Полный распарсенный JSON работы."
        TEXT content_hash "sha256 стабильного содержимого."
        TEXT first_seen_at "Первое наблюдение."
        TEXT observed_at "Время последнего наблюдения страницы работы."
        TEXT last_seen_at "Последнее время совпадения."
    }
    work_snapshots {
        INTEGER work_id FK "Идентификатор работы."
        TEXT observed_at "Время наблюдения."
        TEXT content_hash "sha256 содержимого снимка."
        TEXT data_json "Полный JSON содержимого снимка."
        TEXT last_seen_at "Последнее время совпадения."
    }
    category_groups {
        INTEGER group_id "Идентификатор группы."
        TEXT name "Название группы."
    }
    categories {
        INTEGER category_id "Идентификатор категории."
        TEXT name "Название категории."
        INTEGER group_id FK "Группа категории (может быть NULL)."
    }
    project_categories {
        INTEGER project_id FK "Идентификатор проекта."
        INTEGER category_id "Идентификатор категории."
    }
    files {
        TEXT sha256 "SHA-256 файла (64 hex-символа)."
        INTEGER size_bytes "Размер файла в байтах."
        TEXT mime_type "MIME-тип файла."
        TEXT local_path "Локальный путь файла внутри downloads/."
        TEXT first_seen_at "Первое наблюдение."
        TEXT last_seen_at "Последнее наблюдение."
    }
    file_urls {
        TEXT url UK "URL файла."
        TEXT sha256 FK "SHA-256 отданного контента (NULL при ошибке)."
        TEXT status "Статус загрузки URL."
        INTEGER http_status "HTTP-статус ответа."
        TEXT error "Текст ошибки загрузки."
        TEXT first_seen_at "Первое наблюдение URL."
        TEXT last_seen_at "Последнее наблюдение URL."
    }
    attachments {
        TEXT owner_kind "Тип владельца вложения."
        TEXT owner_key "Ключ владельца (project_id / bid_id / work_id / login)."
        TEXT url "URL файла (ссылка на file_urls.url)."
        TEXT role "Роль файла (attachment / original / preview / external_video …)."
        TEXT original_name "Исходное имя файла."
        TEXT first_seen_at "Первое наблюдение связи."
        TEXT last_seen_at "Последнее наблюдение связи."
    }
    acquisition_receipts {
        TEXT acquisition_id "Идентификатор сборки (ключ квитанции)."
        TEXT kind "Тип сущности (project/employer/freelancer/showcase)."
        TEXT payload_sha256 "sha256 полезной нагрузки, сохранявшейся в квитанции."
        TEXT result_json "JSON результата коммита."
    }
    Entity {
        str kind "Имя сущности в очереди, в urls.entity() и в БД; значение из EntityKind."
        str path "Начало URL после https://freelancehunt.com/ (project/employer/freelancer/showcase/work)."
        Callable shot "Функция shot(url, fetch=..., on_raw=...) → распарсенные данные."
        Callable save "Функция save(data, database, acquisition_id) → квитанция."
        str refresh "Интервал повторного шота: project/profile/portfolio (RefreshInterval)."
        str url_field "Поле распарсенных данных, содержащее собственный URL страницы; showcase использует source_url."
        bool media "Скачивает ли пул медиафайлы после шота."
    }
    EntityKind
    RefreshInterval
    Role
    FileStatus
    AttachmentOwnerKind
    AccessLevel
    ReviewsSource
    ProjectData {
        int project_id "Сайтовый ID проекта."
        str url "Канонический URL страницы."
        str observed_at "Время наблюдения (ISO-8601)."
        str title "Заголовок (name)."
        str description "Описание."
        str|None budget "Бюджет текстом (HTML .assignment-budget)."
        list[EmployerRef] employers "Список {url, name} работодателей."
        dict bids "Результат ставок: advertised_count, collected_count, items[BidData], hidden_notice, notices, public_text, participants, complete, issues, incomplete_reason."
        dict product_json "Нативный Product из JSON-LD (без переименования полей)."
        str public_page_text "Публичный текст страницы."
        dict|None load "Метаданные загрузки raw-шота (complete/issues/pending_requests/scope)."
        list json_issues "Проблемы разбора JSON."
        dict sources "Происхождение полей: title/description/budget/employers/bids → json|html."
        list[int] category_ids "ID категорий (добавляется пулом при обходе)."
        AttachmentCollection|None attachment "Вложение (проектные файлы) после скачивания."
    }
    BidData {
        int bid_id "Сайтовый ID ставки."
        str url "URL проекта с якорем #bid-<id>."
        dict author "{name, url} автора-фрилансера."
        int|None amount "Сумма (data-amount)."
        str|None budget_text "Текст бюджета."
        int|None days "Срок в днях (data-days)."
        str|None duration_text "Текст срока."
        str|None published_at "Время публикации (ISO-8601)."
        str|None text "Текст комментария."
        str|None text_html "HTML комментария."
        int|None rating "Рейтинг (data-rating)."
        bool has_plus "Признак Plus (data-hasplus == '1')."
        list[str] author_statistics "Статистика автора (.stats-cell)."
        str|None positive_reviews "Положительные отзывы."
        str|None negative_reviews "Отрицательные отзывы."
        str|None public_text "Публичный текст ставки."
        list|None links "Ссылки ставки (для bids.links_json)."
    }
    EmployerData {
        int|None profile_id "Внутренний ID профиля (из ReviewsApp)."
        str username "Логин профиля."
        str role "Роль: 'employer'."
        str url "Канонический URL профиля."
        str observed_at "Время наблюдения (ISO-8601)."
        str|None language "Язык страницы (html lang)."
        str name "Отображаемое имя."
        str|None location "Локация (map-pin)."
        list[str] statistics "Статистика (.stats-cell)."
        list[{title,text}] sections "Разделы профиля (h2.widget-title)."
        list[{url,text}] projects "Проекты работодателя (ссылки)."
        dict reviews "Результат отзывов: items, advertised_count, collected_count, source, complete, issues, public_text, links, scope."
        dict profile_json "Нативный Person из JSON-LD."
        dict reviews_config "Конфиг ReviewsApp (profileType/profileId)."
        list[{page,data}] review_pages "Страницы обзоров (исходник)."
        list json_issues "Проблемы разбора JSON."
        str public_page_text "Публичный текст страницы."
        dict|None load "Метаданные загрузки."
        dict sources "Происхождение полей."
    }
    FreelancerData {
        int|None profile_id "Внутренний ID профиля."
        str username "Логин профиля."
        str role "Роль: 'freelancer'."
        str url "Канонический URL профиля."
        str observed_at "Время наблюдения (ISO-8601)."
        str|None language "Язык страницы."
        str name "Отображаемое имя."
        str|None location "Локация."
        str|None status "Статус (.badge)."
        bool has_plus "Признак Plus (img[alt=Plus])."
        list[str] statistics "Статистика (.stats-cell)."
        list[{title,text}] sections "Разделы профиля."
        list[{url,text}] projects "Проекты фрилансера (ссылки)."
        dict portfolio "Портфолио: items[{work_id,title,description,category,preview_url,media_url,published_at,likes,views,links,source_url}], json_media, advertised_count, collected_count, linked_count, complete, links_complete, scope."
        dict reviews "Результат отзывов (см. EmployerData.reviews)."
        dict profile_json "Нативный Person из JSON-LD."
        dict reviews_config "Конфиг ReviewsApp."
        list[{page,data}] review_pages "Страницы обзоров (исходник)."
        list json_issues "Проблемы разбора JSON."
        str public_page_text "Публичный текст страницы."
        dict|None load "Метаданные загрузки."
        dict sources "Происхождение полей."
    }
    ShowcaseData {
        str kind "Константа 'showcase'."
        str source_url "URL страницы работы."
        int source_id "work_id работы."
        str title "Название работы."
        str description "Описание работы."
        dict freelancer "{url, name} владельца."
        None employer "Работодатель (не заполняется, None)."
        int|None project_id "Связанный проект."
        str|None project_url "URL связанного проекта."
        int|None bid_id "Связанная ставка."
        str observed_at "Время наблюдения."
        list[FileDownload] files "Скачанные медиафайлы."
        list references "Неподдерживаемые внешние ссылки."
        list native_json "Нативные ImageObject/VideoObject/AudioObject/CreativeWork."
        dict|None inspection "Результат инспекции медиа (fetch.showcase)."
        list issues "Проблемы разбора."
        dict|None load "Метаданные загрузки."
        str access "Доступ: 'public'."
        bool complete "Полнота сбора."
        dict sources "Происхождение полей (media: json+html, owner: html)."
        str scope "'files_exposed_on_work_page'."
    }
    RawShot {
        str requested_url "Запрошенный URL."
        str url "Эффективный URL после редиректов."
        str html "Декодированный HTML документа."
        str body_b64 "Тело документа в base64."
        list responses "Дополнительные сетевые ответы (напр. страницы обзоров)."
        list[int] document_statuses "HTTP-статусы документа."
        str fetched_at "Время получения (ISO-8601)."
        dict interaction "Метаданные взаимодействия: mode, browser_prepare_executed, http_steps, unresolved, challenge_acceptance, reviews_inferred_empty."
        dict load "Метаданные полноты: complete, issues, pending_requests, scope."
    }
    ReviewPage {
        bool ok "Признак валидности ответа (True)."
        int totalItemCount "Общее число отзывов (>= 0)."
        int pageCount "Число страниц (>= 0)."
        list[ReviewItem] items "Отзывы: каждый имеет reviewId (int > 0) и employer/freelancer {id}."
    }
    FileDownload {
        str url "URL файла."
        str|None name "Желаемое имя файла."
        str role "Роль файла: attachment/original/preview/external_video/unsupported_external."
        str source "Источник обнаружения: html/json."
        str|None provider "Провайдер (напр. 'youtube')."
        str|None discovered_url "Исходный URL до нормализации (напр. для YouTube)."
        str|None kind "Тип ссылки (unsupported_external)."
        str status "Статус: downloaded/error/unhandled."
        str|None local_path "Локальный путь относительно downloads/."
        int|None http_status "HTTP-статус."
        str|None acquisition "Метод получения (http_same_lease / yt_dlp)."
        dict|None media_metadata "Метаданные медиа (YouTube)."
        int|None range_count "Число диапазонов (partial)."
        list|None action_issues "Проблемы действия."
        str|None original_name "Исходное имя файла."
        str|None filename "Имя файла на диске."
        str|None mime_type "MIME-тип."
        int|None bytes "Размер в байтах."
        str|None sha256 "SHA-256 содержимого."
        str|None error "Текст ошибки."
        dict|None diagnostics "Диагностика ошибки."
    }
    SaveReceipt {
        sqlite3.Connection db "Соединение с БД внутри нативной транзакции."
        str|None key "acquisition_id (ключ квитанции)."
        str kind "Тип сущности (project/employer/freelancer/showcase)."
        bool found "Найдена ли уже существующая квитанция."
        object|None result "Результат найденного коммита."
        str digest "sha256 полезной нагрузки (payload_sha256)."
    }
    HttpFetch {
        HubTransport transport "Транспорт Hub (сеанс/cookies/lease)."
        int max_review_pages "Предел страниц обзоров (>= 1)."
        int max_review_items "Предел элементов обзоров (>= 1)."
        int max_review_seconds "Предел времени сбора обзоров (> 0)."
        Callable|None youtube_reader "Читатель YouTube (по умолчанию obtain_youtube)."
        RawShot|None latest "Последний полученный raw-шот."
        str|None lease_id "Идентификатор lease текущего сеанса."
    }
```

---

## Справочник сущностей и полей

### projects

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Текущее состояние проекта Freelancehunt по сайтовому project_id. Журнал изменений хранится в project_snapshots. Индексы: PK(project_id); сторонние индексы bids_project, project_categories_category ссылаются на эту таблицу.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| project_id | `INTEGER` | PK, CHECK(project_id > 0) | Сайтовый идентификатор проекта (положительное целое). |
| url | `TEXT` | NOT NULL | Канонический HTTPS URL страницы проекта. |
| title | `TEXT` |  | Заголовок (name) проекта; из JSON-LD или HTML. |
| description | `TEXT` |  | Описание проекта; из JSON-LD или HTML. |
| budget | `TEXT` |  | Бюджет в текстовом виде (HTML .assignment-budget). |
| data_json | `TEXT` | NOT NULL, CHECK(json_valid(data_json)) | Полный распарсенный JSON проекта без списка ставок и вложений (project_content()). |
| content_hash | `TEXT` | NOT NULL | sha256 стабильного содержимого (без observed_at) для журнала снимков. |
| first_seen_at | `TEXT` | NOT NULL | Первое наблюдение (ISO-8601). |
| observed_at | `TEXT` | NOT NULL | Время последнего наблюдения страницы. |
| last_seen_at | `TEXT` | NOT NULL | Последнее время, когда содержимое совпадало с текущим. |

### project_snapshots

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Журнал снимков проекта: новая строка добавляется только при изменении content_hash; одинаковое наблюдение лишь сдвигает last_seen_at. Индексы: WITHOUT ROWID; PK(project_id, observed_at).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| project_id | `INTEGER` | NOT NULL, FK→projects.project_id, PK(project_id, observed_at) | Идентификатор проекта. |
| observed_at | `TEXT` | NOT NULL, PK(project_id, observed_at) | Время наблюдения (часть составного ключа). |
| content_hash | `TEXT` | NOT NULL | sha256 содержимого на момент снимка. |
| data_json | `TEXT` | NOT NULL, CHECK(json_valid(data_json)) | Полный JSON содержимого снимка. |
| last_seen_at | `TEXT` | NOT NULL | Последнее время, когда содержимое совпадало с этим снимком. |

### freelancers

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Текущее состояние профиля фрилансера по логину из URL. Профиль, увиденный только как ссылка (автор ставки), ещё не имеет data_json. Индексы: UNIQUE INDEX freelancers_profile_id ON freelancers(profile_id) WHERE profile_id IS NOT NULL.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| login | `TEXT` | PK | Логин профиля из URL (без языкового префикса). |
| profile_id | `INTEGER` | UNIQUE (частичный индекс freelancers_profile_id WHERE profile_id IS NOT NULL) | Внутренний ID профиля; NULL, пока профиль виден только как ссылка. |
| url | `TEXT` | NOT NULL | Канонический HTTPS URL профиля. |
| name | `TEXT` |  | Отображаемое имя. |
| data_json | `TEXT` | CHECK(data_json IS NULL OR json_valid(data_json)) | Полный распарсенный JSON профиля (NULL, если страница ещё не собрана). |
| content_hash | `TEXT` |  | sha256 стабильного содержимого профиля. |
| first_seen_at | `TEXT` | NOT NULL | Первое наблюдение. |
| observed_at | `TEXT` |  | Время последнего наблюдения страницы профиля (NULL для ссылки). |
| last_seen_at | `TEXT` | NOT NULL | Последнее время, когда содержимое совпадало. |

### freelancer_snapshots

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Журнал снимков профиля фрилансера; новая строка только при изменении content_hash. Индексы: WITHOUT ROWID; PK(login, observed_at).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| login | `TEXT` | NOT NULL, PK(login, observed_at) | Логин фрилансера (мягкая ссылка на freelancers.login, без явного FK). |
| observed_at | `TEXT` | NOT NULL, PK(login, observed_at) | Время наблюдения. |
| content_hash | `TEXT` | NOT NULL | sha256 содержимого снимка. |
| data_json | `TEXT` | NOT NULL, CHECK(json_valid(data_json)) | Полный JSON содержимого снимка. |
| last_seen_at | `TEXT` | NOT NULL | Последнее время совпадения. |

### employers

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Текущее состояние профиля работодателя по логину из URL. Профиль, увиденный только как ссылка, ещё не имеет data_json. Индексы: UNIQUE INDEX employers_profile_id ON employers(profile_id) WHERE profile_id IS NOT NULL.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| login | `TEXT` | PK | Логин профиля из URL. |
| profile_id | `INTEGER` | UNIQUE (частичный индекс employers_profile_id WHERE profile_id IS NOT NULL) | Внутренний ID профиля; NULL, пока профиль виден только как ссылка. |
| url | `TEXT` | NOT NULL | Канонический HTTPS URL профиля. |
| name | `TEXT` |  | Отображаемое имя. |
| data_json | `TEXT` | CHECK(data_json IS NULL OR json_valid(data_json)) | Полный распарсенный JSON профиля. |
| content_hash | `TEXT` |  | sha256 стабильного содержимого. |
| first_seen_at | `TEXT` | NOT NULL | Первое наблюдение. |
| observed_at | `TEXT` |  | Время последнего наблюдения страницы профиля. |
| last_seen_at | `TEXT` | NOT NULL | Последнее время совпадения. |

### employer_snapshots

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Журнал снимков профиля работодателя; новая строка только при изменении content_hash. Индексы: WITHOUT ROWID; PK(login, observed_at).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| login | `TEXT` | NOT NULL, PK(login, observed_at) | Логин работодателя (мягкая ссылка на employers.login, без явного FK). |
| observed_at | `TEXT` | NOT NULL, PK(login, observed_at) | Время наблюдения. |
| content_hash | `TEXT` | NOT NULL | sha256 содержимого снимка. |
| data_json | `TEXT` | NOT NULL, CHECK(json_valid(data_json)) | Полный JSON содержимого снимка. |
| last_seen_at | `TEXT` | NOT NULL | Последнее время совпадения. |

### login_changes

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Журнал переезда одного profile_id под новый логин: ссылки перемещаются на новый логин. Индексы: WITHOUT ROWID; PK(role, profile_id, old_login, new_login).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| role | `TEXT` | NOT NULL, CHECK(role IN ('freelancer','employer')), PK(role, profile_id, old_login, new_login) | Роль профиля. |
| profile_id | `INTEGER` | NOT NULL, PK(role, profile_id, old_login, new_login) | Внутренний ID профиля, у которого сменился логин. |
| old_login | `TEXT` | NOT NULL, PK(role, profile_id, old_login, new_login) | Прежний логин. |
| new_login | `TEXT` | NOT NULL, PK(role, profile_id, old_login, new_login) | Новый логин. |
| observed_at | `TEXT` | NOT NULL | Время обнаружения смены логина. |

### project_employers

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Связь проект—работодатель (многие ко многим); один проект может иметь несколько работодателей. Индексы: WITHOUT ROWID; PK(project_id, employer_login); INDEX project_employers_employer ON (employer_login).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| project_id | `INTEGER` | NOT NULL, FK→projects.project_id, PK(project_id, employer_login) | Идентификатор проекта. |
| employer_login | `TEXT` | NOT NULL, PK(project_id, employer_login) | Логин работодателя (ссылка на employers.login). |
| first_seen_at | `TEXT` | NOT NULL | Первое наблюдение связи. |
| last_seen_at | `TEXT` | NOT NULL | Последнее наблюдение связи. |

### bids

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Текущее состояние ставки (bid) по bid_id; журнал — в bid_snapshots. Индексы: INDEX bids_project ON (project_id); INDEX bids_freelancer ON (freelancer_login).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| bid_id | `INTEGER` | PK, CHECK(bid_id > 0) | Сайтовый идентификатор ставки. |
| project_id | `INTEGER` | NOT NULL, FK→projects.project_id | Проект, к которому относится ставка. |
| freelancer_login | `TEXT` | NOT NULL | Логин автора ставки (ссылка на freelancers.login). |
| url | `TEXT` |  | URL проекта с якорем #bid-<id>. |
| amount | `INTEGER` |  | Сумма ставки (data-amount). |
| budget_text | `TEXT` |  | Текст бюджета ставки (первая ячейка статистики). |
| days | `INTEGER` |  | Срок в днях (data-days). |
| duration_text | `TEXT` |  | Текст срока (вторая ячейка статистики). |
| published_at | `TEXT` |  | Время публикации ставки (ISO-8601). |
| text | `TEXT` |  | Текст комментария ставки. |
| rating | `INTEGER` |  | Рейтинг (data-rating). |
| has_plus | `INTEGER` |  | Признак Plus-аккаунта (0/1, из data-hasplus). |
| positive_reviews | `TEXT` |  | Текст положительных отзывов. |
| negative_reviews | `TEXT` |  | Текст отрицательных отзывов. |
| public_text | `TEXT` |  | Публичный текст ставки целиком. |
| links_json | `TEXT` |  | JSON массива ссылок ставки (encode(bid.links)). |
| author_statistics_json | `TEXT` |  | JSON статистики автора (encode(bid.author_statistics)). |
| data_json | `TEXT` | NOT NULL, CHECK(json_valid(data_json)) | Полный распарсенный JSON ставки. |
| content_hash | `TEXT` | NOT NULL | sha256 стабильного содержимого ставки. |
| first_seen_at | `TEXT` | NOT NULL | Первое наблюдение. |
| observed_at | `TEXT` | NOT NULL | Время последнего наблюдения. |
| last_seen_at | `TEXT` | NOT NULL | Последнее время совпадения. |

### bid_snapshots

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Журнал снимков ставки; новая строка только при изменении content_hash. Индексы: WITHOUT ROWID; PK(bid_id, observed_at).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| bid_id | `INTEGER` | NOT NULL, FK→bids.bid_id, PK(bid_id, observed_at) | Идентификатор ставки. |
| observed_at | `TEXT` | NOT NULL, PK(bid_id, observed_at) | Время наблюдения. |
| content_hash | `TEXT` | NOT NULL | sha256 содержимого снимка. |
| data_json | `TEXT` | NOT NULL, CHECK(json_valid(data_json)) | Полный JSON содержимого снимка. |
| last_seen_at | `TEXT` | NOT NULL | Последнее время совпадения. |

### works

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Текущее состояние портфолио-работы по work_id; работа, увиденная только в списке, ещё не имеет data_json. Индексы: INDEX works_freelancer ON (freelancer_login).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| work_id | `INTEGER` | PK, CHECK(work_id > 0) | Сайтовый идентификатор работы. |
| freelancer_login | `TEXT` |  | Логин автора (ссылка на freelancers.login). |
| project_id | `INTEGER` |  | Связанный проект (мягкая ссылка). |
| bid_id | `INTEGER` |  | Связанная ставка (мягкая ссылка). |
| title | `TEXT` |  | Название работы. |
| description | `TEXT` |  | Описание работы. |
| source_url | `TEXT` |  | URL страницы работы (showcase). |
| data_json | `TEXT` | CHECK(data_json IS NULL OR json_valid(data_json)) | Полный распарсенный JSON работы. |
| content_hash | `TEXT` |  | sha256 стабильного содержимого. |
| first_seen_at | `TEXT` | NOT NULL | Первое наблюдение. |
| observed_at | `TEXT` |  | Время последнего наблюдения страницы работы. |
| last_seen_at | `TEXT` | NOT NULL | Последнее время совпадения. |

### work_snapshots

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Журнал снимков портфолио-работы; новая строка только при изменении content_hash. Индексы: WITHOUT ROWID; PK(work_id, observed_at).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| work_id | `INTEGER` | NOT NULL, FK→works.work_id, PK(work_id, observed_at) | Идентификатор работы. |
| observed_at | `TEXT` | NOT NULL, PK(work_id, observed_at) | Время наблюдения. |
| content_hash | `TEXT` | NOT NULL | sha256 содержимого снимка. |
| data_json | `TEXT` | NOT NULL, CHECK(json_valid(data_json)) | Полный JSON содержимого снимка. |
| last_seen_at | `TEXT` | NOT NULL | Последнее время совпадения. |

### category_groups

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Группы категорий Freelancehunt.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| group_id | `INTEGER` | PK, CHECK(group_id > 0) | Идентификатор группы. |
| name | `TEXT` | NOT NULL | Название группы. |

### categories

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Категории (специализации) Freelancehunt.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| category_id | `INTEGER` | PK, CHECK(category_id > 0) | Идентификатор категории. |
| name | `TEXT` | NOT NULL | Название категории. |
| group_id | `INTEGER` | FK→category_groups.group_id | Группа категории (может быть NULL). |

### project_categories

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Join-таблица «многие ко многим» между проектами и категориями. Индексы: WITHOUT ROWID; PK(project_id, category_id); INDEX project_categories_category ON (category_id).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| project_id | `INTEGER` | NOT NULL, FK→projects.project_id, PK(project_id, category_id) | Идентификатор проекта. |
| category_id | `INTEGER` | NOT NULL, CHECK(category_id > 0), PK(project_id, category_id) | Идентификатор категории. |

### files

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Скачанный контент: одна строка на каждый уникальный файл (по sha256).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| sha256 | `TEXT` | PK, CHECK(length(sha256) = 64) | SHA-256 файла (64 hex-символа). |
| size_bytes | `INTEGER` | NOT NULL, CHECK(size_bytes > 0) | Размер файла в байтах. |
| mime_type | `TEXT` |  | MIME-тип файла. |
| local_path | `TEXT` | NOT NULL | Локальный путь файла внутри downloads/. |
| first_seen_at | `TEXT` | NOT NULL | Первое наблюдение. |
| last_seen_at | `TEXT` | NOT NULL | Последнее наблюдение. |

### file_urls

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Что отдал каждый URL: один URL может позже отдавать новый контент; неудачная загрузка не имеет sha256. Индексы: CHECK((status='downloaded') = (sha256 IS NOT NULL)); UNIQUE INDEX file_urls_content ON (url, sha256) WHERE sha256 IS NOT NULL; UNIQUE INDEX file_urls_failed ON (url) WHERE sha256 IS NULL; INDEX file_urls_sha256 ON (sha256).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| url | `TEXT` | NOT NULL, UNIQUE (частичные индексы file_urls_content/file_urls_failed) | URL файла. |
| sha256 | `TEXT` | FK→files.sha256 | SHA-256 отданного контента (NULL при ошибке). |
| status | `TEXT` | NOT NULL, CHECK(status IN ('downloaded','error')) | Статус загрузки URL. |
| http_status | `INTEGER` |  | HTTP-статус ответа. |
| error | `TEXT` |  | Текст ошибки загрузки. |
| first_seen_at | `TEXT` | NOT NULL | Первое наблюдение URL. |
| last_seen_at | `TEXT` | NOT NULL | Последнее наблюдение URL. |

### attachments

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Какому проекту, ставке, работе или фрилансеру принадлежит URL файла. Индексы: WITHOUT ROWID; PK(owner_kind, owner_key, url); INDEX attachments_url ON (url).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| owner_kind | `TEXT` | NOT NULL, CHECK(owner_kind IN ('project','bid','work','freelancer')), PK(owner_kind, owner_key, url) | Тип владельца вложения. |
| owner_key | `TEXT` | NOT NULL, PK(owner_kind, owner_key, url) | Ключ владельца (project_id / bid_id / work_id / login). |
| url | `TEXT` | NOT NULL, PK(owner_kind, owner_key, url) | URL файла (ссылка на file_urls.url). |
| role | `TEXT` |  | Роль файла (attachment / original / preview / external_video …). |
| original_name | `TEXT` |  | Исходное имя файла. |
| first_seen_at | `TEXT` | NOT NULL | Первое наблюдение связи. |
| last_seen_at | `TEXT` | NOT NULL | Последнее наблюдение связи. |

### acquisition_receipts

**Вид:** таблица (SQLite) · **Источник:** `freelancehunt/db/schema_v2.sql`

Необязательные квитанции сборки, коммитящиеся каждым нативным сохранителем сущности; позволяют воспроизвести результат коммита по acquisition_id. DDL дублируется в db/receipts.py (SaveReceipt).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| acquisition_id | `TEXT` | PK | Идентификатор сборки (ключ квитанции). |
| kind | `TEXT` | NOT NULL | Тип сущности (project/employer/freelancer/showcase). |
| payload_sha256 | `TEXT` | NOT NULL | sha256 полезной нагрузки, сохранявшейся в квитанции. |
| result_json | `TEXT` | NOT NULL | JSON результата коммита. |

### Entity

**Вид:** dataclass · **Источник:** `freelancehunt/entities.py`

Контракт каждого вида страницы, которую собирает Freelancehunt: имя в очереди, URL, шот, сохранение, интервал обновления, поле URL и признак медиа. Замороженный dataclass (frozen=True). Реестр ENTITIES содержит project/employer/freelancer/showcase; BY_KIND отображает kind → Entity.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| kind | `str` |  | Имя сущности в очереди, в urls.entity() и в БД; значение из EntityKind. |
| path | `str` |  | Начало URL после https://freelancehunt.com/ (project/employer/freelancer/showcase/work). |
| shot | `Callable` |  | Функция shot(url, fetch=..., on_raw=...) → распарсенные данные. |
| save | `Callable` |  | Функция save(data, database, acquisition_id) → квитанция. |
| refresh | `str` |  | Интервал повторного шота: project/profile/portfolio (RefreshInterval). |
| url_field | `str` | DEFAULT "url" | Поле распарсенных данных, содержащее собственный URL страницы; showcase использует source_url. |
| media | `bool` | DEFAULT False | Скачивает ли пул медиафайлы после шота. |

### EntityKind

**Вид:** enum / классификатор · **Источник:** `freelancehunt/entities.py`

Виды страниц/сущностей площадки (kind в Entity и в БД). Значения: project, employer, freelancer, showcase.


### RefreshInterval

**Вид:** enum / классификатор · **Источник:** `freelancehunt/entities.py`

Интервалы повторного шота; в jobs.py интервалы project=900с, profile=86400с, portfolio=30*86400с. Значения: project, profile, portfolio.


### Role

**Вид:** enum / классификатор · **Источник:** `freelancehunt/db/schema_v2.sql`

Роль профиля (login_changes.role, urls.profile_url/login). В API-обзорах profileType фрилансера = 'developer'. Значения: freelancer, employer.


### FileStatus

**Вид:** enum / классификатор · **Источник:** `freelancehunt/db/schema_v2.sql`

Статус загрузки файла (file_urls.status CHECK: downloaded/error; ссылки-заглушки используют unhandled). Значения: downloaded, error, unhandled.


### AttachmentOwnerKind

**Вид:** enum / классификатор · **Источник:** `freelancehunt/db/schema_v2.sql`

Типы владельцев вложений (attachments.owner_kind CHECK). Значения: project, bid, work, freelancer.


### AccessLevel

**Вид:** enum / классификатор · **Источник:** `freelancehunt/parsing/project.py`

Доступность вложений на странице (parse_project_files access). Значения: public, login_required.


### ReviewsSource

**Вид:** enum / классификатор · **Источник:** `freelancehunt/parsing/reviews.py`

Источник данных отзывов (reviews.source). Значения: json, html, unavailable, inferred_absent.


### ProjectData

**Вид:** контракт / interface · **Источник:** `freelancehunt/parsing/project.py`

Распарсенный результат страницы проекта (pack_project + вложение). Сохраняется в projects.data_json (через project_content) и в project_snapshots.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| project_id | `int` |  | Сайтовый ID проекта. |
| url | `str` |  | Канонический URL страницы. |
| observed_at | `str` |  | Время наблюдения (ISO-8601). |
| title | `str` |  | Заголовок (name). |
| description | `str` |  | Описание. |
| budget | `str\|None` |  | Бюджет текстом (HTML .assignment-budget). |
| employers | `list[EmployerRef]` |  | Список {url, name} работодателей. |
| bids | `dict` |  | Результат ставок: advertised_count, collected_count, items[BidData], hidden_notice, notices, public_text, participants, complete, issues, incomplete_reason. |
| product_json | `dict` |  | Нативный Product из JSON-LD (без переименования полей). |
| public_page_text | `str` |  | Публичный текст страницы. |
| load | `dict\|None` |  | Метаданные загрузки raw-шота (complete/issues/pending_requests/scope). |
| json_issues | `list` |  | Проблемы разбора JSON. |
| sources | `dict` |  | Происхождение полей: title/description/budget/employers/bids → json\|html. |
| category_ids | `list[int]` |  | ID категорий (добавляется пулом при обходе). |
| attachment | `AttachmentCollection\|None` |  | Вложение (проектные файлы) после скачивания. |

### BidData

**Вид:** контракт / interface · **Источник:** `freelancehunt/parsing/project.py`

Распарсенная ставка (элемент parse_bids_html). Сохраняется в bids.data_json и в bid_snapshots.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| bid_id | `int` |  | Сайтовый ID ставки. |
| url | `str` |  | URL проекта с якорем #bid-<id>. |
| author | `dict` |  | {name, url} автора-фрилансера. |
| amount | `int\|None` |  | Сумма (data-amount). |
| budget_text | `str\|None` |  | Текст бюджета. |
| days | `int\|None` |  | Срок в днях (data-days). |
| duration_text | `str\|None` |  | Текст срока. |
| published_at | `str\|None` |  | Время публикации (ISO-8601). |
| text | `str\|None` |  | Текст комментария. |
| text_html | `str\|None` |  | HTML комментария. |
| rating | `int\|None` |  | Рейтинг (data-rating). |
| has_plus | `bool` |  | Признак Plus (data-hasplus == '1'). |
| author_statistics | `list[str]` |  | Статистика автора (.stats-cell). |
| positive_reviews | `str\|None` |  | Положительные отзывы. |
| negative_reviews | `str\|None` |  | Отрицательные отзывы. |
| public_text | `str\|None` |  | Публичный текст ставки. |
| links | `list\|None` |  | Ссылки ставки (для bids.links_json). |

### EmployerData

**Вид:** контракт / interface · **Источник:** `freelancehunt/parsing/employer.py`

Распарсенный результат профиля работодателя (pack_employer). Сохраняется в employers.data_json и employer_snapshots.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| profile_id | `int\|None` |  | Внутренний ID профиля (из ReviewsApp). |
| username | `str` |  | Логин профиля. |
| role | `str` |  | Роль: 'employer'. |
| url | `str` |  | Канонический URL профиля. |
| observed_at | `str` |  | Время наблюдения (ISO-8601). |
| language | `str\|None` |  | Язык страницы (html lang). |
| name | `str` |  | Отображаемое имя. |
| location | `str\|None` |  | Локация (map-pin). |
| statistics | `list[str]` |  | Статистика (.stats-cell). |
| sections | `list[{title,text}]` |  | Разделы профиля (h2.widget-title). |
| projects | `list[{url,text}]` |  | Проекты работодателя (ссылки). |
| reviews | `dict` |  | Результат отзывов: items, advertised_count, collected_count, source, complete, issues, public_text, links, scope. |
| profile_json | `dict` |  | Нативный Person из JSON-LD. |
| reviews_config | `dict` |  | Конфиг ReviewsApp (profileType/profileId). |
| review_pages | `list[{page,data}]` |  | Страницы обзоров (исходник). |
| json_issues | `list` |  | Проблемы разбора JSON. |
| public_page_text | `str` |  | Публичный текст страницы. |
| load | `dict\|None` |  | Метаданные загрузки. |
| sources | `dict` |  | Происхождение полей. |

### FreelancerData

**Вид:** контракт / interface · **Источник:** `freelancehunt/parsing/freelancer.py`

Распарсенный результат профиля фрилансера (pack_freelancer). Сохраняется в freelancers.data_json и freelancer_snapshots.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| profile_id | `int\|None` |  | Внутренний ID профиля. |
| username | `str` |  | Логин профиля. |
| role | `str` |  | Роль: 'freelancer'. |
| url | `str` |  | Канонический URL профиля. |
| observed_at | `str` |  | Время наблюдения (ISO-8601). |
| language | `str\|None` |  | Язык страницы. |
| name | `str` |  | Отображаемое имя. |
| location | `str\|None` |  | Локация. |
| status | `str\|None` |  | Статус (.badge). |
| has_plus | `bool` |  | Признак Plus (img[alt=Plus]). |
| statistics | `list[str]` |  | Статистика (.stats-cell). |
| sections | `list[{title,text}]` |  | Разделы профиля. |
| projects | `list[{url,text}]` |  | Проекты фрилансера (ссылки). |
| portfolio | `dict` |  | Портфолио: items[{work_id,title,description,category,preview_url,media_url,published_at,likes,views,links,source_url}], json_media, advertised_count, collected_count, linked_count, complete, links_complete, scope. |
| reviews | `dict` |  | Результат отзывов (см. EmployerData.reviews). |
| profile_json | `dict` |  | Нативный Person из JSON-LD. |
| reviews_config | `dict` |  | Конфиг ReviewsApp. |
| review_pages | `list[{page,data}]` |  | Страницы обзоров (исходник). |
| json_issues | `list` |  | Проблемы разбора JSON. |
| public_page_text | `str` |  | Публичный текст страницы. |
| load | `dict\|None` |  | Метаданные загрузки. |
| sources | `dict` |  | Происхождение полей. |

### ShowcaseData

**Вид:** контракт / interface · **Источник:** `freelancehunt/parsing/showcase.py`

Распарсенный результат страницы портфолио-работы (parse_showcase). Сохраняется в works.data_json и work_snapshots.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| kind | `str` |  | Константа 'showcase'. |
| source_url | `str` |  | URL страницы работы. |
| source_id | `int` |  | work_id работы. |
| title | `str` |  | Название работы. |
| description | `str` |  | Описание работы. |
| freelancer | `dict` |  | {url, name} владельца. |
| employer | `None` |  | Работодатель (не заполняется, None). |
| project_id | `int\|None` |  | Связанный проект. |
| project_url | `str\|None` |  | URL связанного проекта. |
| bid_id | `int\|None` |  | Связанная ставка. |
| observed_at | `str` |  | Время наблюдения. |
| files | `list[FileDownload]` |  | Скачанные медиафайлы. |
| references | `list` |  | Неподдерживаемые внешние ссылки. |
| native_json | `list` |  | Нативные ImageObject/VideoObject/AudioObject/CreativeWork. |
| inspection | `dict\|None` |  | Результат инспекции медиа (fetch.showcase). |
| issues | `list` |  | Проблемы разбора. |
| load | `dict\|None` |  | Метаданные загрузки. |
| access | `str` |  | Доступ: 'public'. |
| complete | `bool` |  | Полнота сбора. |
| sources | `dict` |  | Происхождение полей (media: json+html, owner: html). |
| scope | `str` |  | 'files_exposed_on_work_page'. |

### RawShot

**Вид:** контракт / interface · **Источник:** `freelancehunt/internals/http.py`

Формат исходного (raw) HTTP-шота страницы, который получают fetch-функции и разбирают parsing-функции.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| requested_url | `str` |  | Запрошенный URL. |
| url | `str` |  | Эффективный URL после редиректов. |
| html | `str` |  | Декодированный HTML документа. |
| body_b64 | `str` |  | Тело документа в base64. |
| responses | `list` |  | Дополнительные сетевые ответы (напр. страницы обзоров). |
| document_statuses | `list[int]` |  | HTTP-статусы документа. |
| fetched_at | `str` |  | Время получения (ISO-8601). |
| interaction | `dict` |  | Метаданные взаимодействия: mode, browser_prepare_executed, http_steps, unresolved, challenge_acceptance, reviews_inferred_empty. |
| load | `dict` |  | Метаданные полноты: complete, issues, pending_requests, scope. |

### ReviewPage

**Вид:** контракт / interface · **Источник:** `freelancehunt/parsing/reviews.py`

Контракт страницы отзывов (endpoint /profile/dofetchreviews/about/{employer|developer}/profile/<id>?page=N), проверяемый valid_reviews().

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| ok | `bool` |  | Признак валидности ответа (True). |
| totalItemCount | `int` |  | Общее число отзывов (>= 0). |
| pageCount | `int` |  | Число страниц (>= 0). |
| items | `list[ReviewItem]` |  | Отзывы: каждый имеет reviewId (int > 0) и employer/freelancer {id}. |

### FileDownload

**Вид:** контракт / interface · **Источник:** `freelancehunt/internals/files.py`

Результат скачивания одного файла (download_one); форма элемента collection.downloads, который попадает в attachments/files/file_urls.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| url | `str` |  | URL файла. |
| name | `str\|None` |  | Желаемое имя файла. |
| role | `str` |  | Роль файла: attachment/original/preview/external_video/unsupported_external. |
| source | `str` |  | Источник обнаружения: html/json. |
| provider | `str\|None` |  | Провайдер (напр. 'youtube'). |
| discovered_url | `str\|None` |  | Исходный URL до нормализации (напр. для YouTube). |
| kind | `str\|None` |  | Тип ссылки (unsupported_external). |
| status | `str` |  | Статус: downloaded/error/unhandled. |
| local_path | `str\|None` |  | Локальный путь относительно downloads/. |
| http_status | `int\|None` |  | HTTP-статус. |
| acquisition | `str\|None` |  | Метод получения (http_same_lease / yt_dlp). |
| media_metadata | `dict\|None` |  | Метаданные медиа (YouTube). |
| range_count | `int\|None` |  | Число диапазонов (partial). |
| action_issues | `list\|None` |  | Проблемы действия. |
| original_name | `str\|None` |  | Исходное имя файла. |
| filename | `str\|None` |  | Имя файла на диске. |
| mime_type | `str\|None` |  | MIME-тип. |
| bytes | `int\|None` |  | Размер в байтах. |
| sha256 | `str\|None` |  | SHA-256 содержимого. |
| error | `str\|None` |  | Текст ошибки. |
| diagnostics | `dict\|None` |  | Диагностика ошибки. |

### SaveReceipt

**Вид:** класс · **Источник:** `freelancehunt/db/receipts.py`

Класс-контракт необязательной квитанции сборки; отображается на таблицу acquisition_receipts и позволяет воспроизвести результат коммита по acquisition_id.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| db | `sqlite3.Connection` |  | Соединение с БД внутри нативной транзакции. |
| key | `str\|None` |  | acquisition_id (ключ квитанции). |
| kind | `str` |  | Тип сущности (project/employer/freelancer/showcase). |
| found | `bool` |  | Найдена ли уже существующая квитанция. |
| result | `object\|None` |  | Результат найденного коммита. |
| digest | `str` |  | sha256 полезной нагрузки (payload_sha256). |

### HttpFetch

**Вид:** класс · **Источник:** `freelancehunt/internals/http.py`

Контракт HTTP-сборки raw-шота на одном сеансе Hub: получает документ, разворачивает известные endpoint'ы обзоров и отдаёт raw-формат (RawShot).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| transport | `HubTransport` |  | Транспорт Hub (сеанс/cookies/lease). |
| max_review_pages | `int` |  | Предел страниц обзоров (>= 1). |
| max_review_items | `int` |  | Предел элементов обзоров (>= 1). |
| max_review_seconds | `int` |  | Предел времени сбора обзоров (> 0). |
| youtube_reader | `Callable\|None` |  | Читатель YouTube (по умолчанию obtain_youtube). |
| latest | `RawShot\|None` |  | Последний полученный raw-шот. |
| lease_id | `str\|None` |  | Идентификатор lease текущего сеанса. |

