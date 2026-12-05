# Карта сущностей — Fiverr

Полная схема: все сущности, поля с типами и ограничениями, связи с кардинальностью. Рендерится в Mermaid на GitHub/GitLab/VS Code.

## Диаграмма связей

```mermaid
erDiagram
    sources ||--o{ observations : "source_id"
    sources ||--o{ source_notes : "source_id"
    sources ||--o{ collection_runs : "source_id"
    sources ||--|| producer_registry : "source_id"
    source_notes }o--|| sources : "source_id"
    collection_runs }o--|| sources : "source_id"
    collection_runs ||--o{ observations : "run_id"
    collection_runs ||--o{ run_events : "run_id"
    collection_runs ||--o{ attempt_events : "run_id"
    collection_runs ||--o{ search_pages : "run_id"
    collection_runs ||--|| run_producers : "run_id"
    run_events }o--|| collection_runs : "run_id"
    attempt_events }o--|| collection_runs : "run_id"
    observations }o--|| sources : "source_id"
    observations }o--|| collection_runs : "run_id"
    observations ||--o{ users : "observation_id"
    observations ||--o{ sellers : "observation_id"
    observations ||--o{ gigs : "observation_id"
    observations ||--o{ categories : "observation_id"
    observations ||--o{ media : "observation_id"
    observations ||--o{ reviews : "observation_id"
    observations ||--o{ download_events : "observation_id"
    observations ||--|| observation_producers : "observation_id"
    users }o--|| observations : "observation_id"
    users ||--o{ sellers : "user_row_id"
    users ||--o{ reviews : "author_row_id"
    sellers }o--|| observations : "observation_id"
    sellers }o--|| users : "user_row_id"
    sellers ||--o{ gigs : "seller_row_id"
    gigs }o--|| observations : "observation_id"
    gigs }o--|| sellers : "seller_row_id"
    gigs ||--o{ gig_categories : "gig_row_id"
    gigs ||--o{ reviews : "gig_row_id"
    gigs ||--o{ media : "gig_row_id"
    gigs ||--o{ search_hits : "gig_row_id"
    categories }o--|| observations : "observation_id"
    categories }o--|| categories : "parent_row_id"
    categories ||--o{ gig_categories : "category_row_id"
    gig_categories }o--|| gigs : "gig_row_id"
    gig_categories }o--|| categories : "category_row_id"
    reviews }o--|| observations : "observation_id"
    reviews }o--|| gigs : "gig_row_id"
    reviews }o--|| users : "author_row_id"
    media }o--|| observations : "observation_id"
    media }o--|| gigs : "gig_row_id"
    media ||--o{ media_links : "media_row_id"
    media_links }o--|| observations : "observation_id"
    media_links }o--|| media : "media_row_id"
    media_links ||--o{ download_events : "media_link_id"
    download_events }o--|| observations : "observation_id"
    download_events }o--|| media_links : "media_link_id"
    download_events ||--|| download_event_producers : "download_id"
    search_pages ||--|| observations : "observation_id"
    search_pages }o--|| collection_runs : "run_id"
    search_pages ||--o{ search_hits : "observation_id"
    search_hits }o--|| search_pages : "observation_id"
    search_hits }o--|| gigs : "gig_row_id"
    portfolio_projects }o--|| observations : "observation_id"
    portfolio_projects ||--o{ portfolio_media : "project_id"
    portfolio_media }o--|| portfolio_projects : "project_id"
    portfolio_media ||--o{ portfolio_media_links : "media_row_id"
    portfolio_media_links }o--|| portfolio_media : "media_row_id"
    portfolio_media_links ||--o{ portfolio_download_events : "media_link_id"
    portfolio_download_events }o--|| portfolio_media_links : "media_link_id"
    producer_registry ||--|| sources : "source_id"
    producer_registry ||--o{ producer_rules : "producer_source_id"
    producer_registry ||--o{ run_producers : "producer_source_id"
    producer_registry ||--o{ observation_producers : "producer_source_id"
    producer_registry ||--o{ download_event_producers : "producer_source_id"
    producer_rules }o--|| producer_registry : "producer_source_id"
    run_producers ||--|| collection_runs : "run_id"
    run_producers }o--|| producer_registry : "producer_source_id"
    observation_producers ||--|| observations : "observation_id"
    observation_producers }o--|| producer_registry : "producer_source_id"
    download_event_producers ||--|| download_events : "download_id"
    download_event_producers }o--|| producer_registry : "producer_source_id"
    fiverr_campaigns ||--o{ fiverr_ranking_pages : "campaign_id"
    fiverr_ranking_pages }o--|| fiverr_campaigns : "campaign_id"
    fiverr_ranking_pages ||--o{ fiverr_ranking_hits : "task_id"
    fiverr_ranking_hits }o--|| fiverr_ranking_pages : "(campaign_id,task_id)"
    fiverr_category_scopes ||--o{ fiverr_category_scope_roots : "scope_id"
    fiverr_category_scopes ||--o{ fiverr_category_scope_tasks : "scope_id"
    fiverr_category_scopes ||--o{ fiverr_category_scope_links : "scope_id"
    fiverr_category_scopes ||--o{ fiverr_category_scope_expansions : "scope_id"
    fiverr_category_scope_roots }o--|| fiverr_category_scopes : "scope_id"
    fiverr_category_scope_tasks }o--|| fiverr_category_scopes : "scope_id"
    fiverr_category_scope_links }o--|| fiverr_category_scopes : "scope_id"
    fiverr_category_scope_expansions }o--|| fiverr_category_scopes : "scope_id"
    GigDetailModel ||--|| GigProjection : "projection"
    GigDetailModel ||--o{ ReviewProjection : "reviews"
    GigDetailModel ||--o{ MediaProjection : "media"
    ParsedGigEnvelope ||--|| RawGigEnvelope : "raw"
    sources {
        INTEGER source_id "Внутренний числовой идентификатор источника."
        TEXT source_key UK "Стабильный составной ключ (JSON-кодированный [source_type, key])."
        TEXT source_type "Тип источника (parser, search_query, gig_url, gig_url_list, catalogue, external_dataset, file_import, manual)."
        TEXT name "Человекочитаемое имя источника."
        TEXT locator "Локатор (URL или путь), если применимо."
        TEXT metadata_json "Произвольные метаданные в JSON."
        TEXT provenance_description "Обязательное описание происхождения и назначения."
        TEXT created_at "ISO-8601 момент регистрации источника."
    }
    source_notes {
        TEXT note_id "Идентификатор заметки."
        INTEGER source_id FK "Источник, к которому относится заметка."
        TEXT created_at "Момент создания заметки."
        TEXT body "Текст заметки."
    }
    collection_runs {
        TEXT run_id "Идентификатор запуска."
        INTEGER source_id FK "Источник данных запуска."
        TEXT kind "Тип запуска (search/category/pipeline/bulk_details/details/catalogue/import и др.)."
        TEXT created_at "Момент создания запуска."
        TEXT config_json "Конфигурация запуска в JSON."
        TEXT loaded_at "Момент записи в БД."
    }
    run_events {
        INTEGER event_seq "Монотонный порядковый номер события."
        TEXT event_id UK "Уникальный идентификатор события (content hash)."
        TEXT run_id FK "Запуск, к которому относится событие."
        TEXT logged_at "Момент логирования."
        TEXT status_json "Снимок статуса в JSON."
    }
    attempt_events {
        TEXT event_id "Идентификатор события попытки."
        TEXT run_id FK "Запуск, к которому относится попытка."
        TEXT record_key "Ключ записи (имя файла/индекс)."
        TEXT logged_at "Момент логирования."
        TEXT record_json "Содержимое попытки в JSON."
    }
    observations {
        TEXT observation_id "Уникальный acquisition id наблюдения."
        INTEGER source_id FK "Источник данных наблюдения."
        TEXT kind "Тип наблюдения (gig_detail, search_page, category_page, portfolio_project, gig_availability, gig_collection_failure, external_record и др.)."
        TEXT observed_at "Момент фактического наблюдения."
        TEXT loaded_at "Момент записи в БД."
        TEXT source_url "URL источника."
        TEXT provider "Транспортный провайдер."
        TEXT run_id FK "Запуск, породивший наблюдение."
        TEXT context_json "Контекст сбора в JSON."
        TEXT payload_sha256 "SHA-256 сериализованного payload."
        TEXT payload_json "Неизменяемый payload в JSON."
    }
    users {
        TEXT row_id "Детерминированный идентификатор строки identity(observation_id, path)."
        TEXT observation_id FK, UK "Наблюдение-владелец строки."
        TEXT platform_user_id "Нативный ID пользователя на платформе."
        TEXT username "Имя пользователя Fiverr."
        TEXT raw_json "Исходный объект пользователя в JSON."
    }
    sellers {
        TEXT row_id "identity(observation_id, 'seller') и др. детерминированные пути."
        TEXT observation_id FK, UK "Наблюдение-владелец."
        TEXT seller_id "Нативный sellerId платформы."
        TEXT user_row_id FK "Связанная строка пользователя."
        TEXT raw_json "Исходные данные продавца в JSON."
    }
    gigs {
        TEXT row_id "identity(observation_id, 'gig')."
        TEXT observation_id FK, UK "Наблюдение-владелец."
        TEXT gig_id "Нативный gigId платформы."
        TEXT seller_row_id FK "Связанный продавец."
        TEXT details_url "Канонический URL страницы гига."
        TEXT title "Заголовок гига."
        TEXT packages_json "Пакеты цен в JSON (nullable)."
        TEXT raw_json "Полный исходный payload гига в JSON."
    }
    categories {
        TEXT row_id "identity(observation_id, 'category', role)."
        TEXT observation_id FK, UK "Наблюдение-владелец."
        TEXT category_id "Нативный ID категории."
        TEXT parent_row_id FK "Родительская категория в иерархии."
        TEXT name "Название категории."
        TEXT raw_json "Исходные данные категории в JSON."
    }
    gig_categories {
        TEXT row_id "identity(category_row_id, 'link')."
        TEXT observation_id FK "Наблюдение-владелец."
        TEXT gig_row_id FK "Гиг."
        TEXT category_row_id FK "Категория."
        TEXT role "Роль категории: category_id/sub_category_id/nested_sub_category_id."
    }
    reviews {
        TEXT row_id "identity(observation_id, 'reviews[index]')."
        TEXT observation_id FK "Наблюдение-владелец."
        TEXT review_id "Нативный ID отзыва."
        TEXT gig_row_id FK "Гиг, к которому относится отзыв."
        TEXT author_row_id FK "Автор отзыва."
        REAL rating "Оценка от 0 до 5."
        TEXT created_at "Дата создания отзыва."
        TEXT raw_json "Исходный объект отзыва в JSON."
    }
    media {
        TEXT row_id "identity(observation_id, path)."
        TEXT observation_id FK, UK "Наблюдение-владелец."
        TEXT gig_row_id FK "Гиг-владелец медиа."
        INTEGER position "Позиция в галерее (1-based)."
        TEXT scope "Область медиа: gig_gallery/delivered_work/seller_portfolio/…"
        TEXT kind "Тип медиа (image/video/project_preview/…)."
        TEXT raw_json "Исходный слайд/элемент в JSON."
    }
    media_links {
        TEXT row_id "identity(media_row_id, field)."
        TEXT observation_id FK, UK "Наблюдение-владелец."
        TEXT media_row_id FK "Медиа-элемент-владелец."
        TEXT url "Наблюдаемый URL."
        TEXT source_path "Путь к полю в исходном payload."
        INTEGER requires_resolution "Требует ли URL разрешения PLACEHOLDER."
    }
    download_events {
        TEXT download_id "UUID события скачивания."
        TEXT observation_id FK "Наблюдение-владелец."
        TEXT media_link_id FK "Скачиваемая ссылка."
        TEXT started_at "Начало скачивания."
        TEXT finished_at "Завершение скачивания."
        TEXT status "downloaded/reused_in_run/reused_cached/failed."
        INTEGER http_status "HTTP-код ответа."
        TEXT content_type "Content-Type тела."
        INTEGER byte_size "Размер файла в байтах."
        TEXT file_sha256 "SHA-256 файла."
        TEXT local_path "Локальный путь сохранённого файла."
        TEXT error "Код ошибки при неудаче."
        TEXT provider "Провайдер скачивания (hub_cdn/local_cache)."
    }
    search_pages {
        TEXT observation_id FK "Наблюдение страницы поиска."
        TEXT run_id FK, UK "Поисковый запуск."
        INTEGER page "Номер страницы."
        INTEGER has_more "Есть ли следующие страницы."
    }
    search_hits {
        TEXT row_id "identity(observation_id, path, 'hit')."
        TEXT observation_id FK "Наблюдение страницы поиска."
        TEXT gig_row_id FK "Гиг на позиции."
        INTEGER position_on_page "Позиция на странице."
        TEXT source_path "Путь к исходной карточке в payload."
        TEXT section "Секция: search/recommendation."
    }
    portfolio_projects {
        TEXT row_id "identity(observation_id, 'portfolio_project')."
        TEXT observation_id FK, UK "Наблюдение проекта."
        TEXT username "Имя продавца."
        TEXT project_id "Нативный ID проекта."
        TEXT title "Заголовок проекта."
        INTEGER content_complete "Полнота содержимого (0/1)."
        TEXT raw_json "Исходный проект в JSON."
    }
    portfolio_media {
        TEXT row_id "identity(observation_id, 'items.nodes[i]')."
        TEXT observation_id FK, UK "Наблюдение проекта."
        TEXT project_id "Проект-владелец."
        INTEGER position "Позиция узла (1-based)."
        TEXT scope "Область (seller_portfolio_project)."
        TEXT kind "Content-Type вложения."
        TEXT raw_json "Исходный узел в JSON."
    }
    portfolio_media_links {
        TEXT row_id "identity(media_row_id, field)."
        TEXT observation_id FK "Наблюдение проекта."
        TEXT media_row_id "Медиа-узел-владелец."
        TEXT url "Наблюдаемый URL."
        TEXT source_path "Путь к полю вложения."
        INTEGER requires_resolution "Требует ли URL разрешения."
    }
    portfolio_download_events {
        TEXT download_id "UUID события."
        TEXT observation_id FK "Наблюдение проекта."
        TEXT media_link_id FK "Скачиваемая ссылка."
        TEXT started_at "Начало."
        TEXT finished_at "Завершение."
        TEXT status "Статус скачивания."
        INTEGER http_status "HTTP-код."
        TEXT content_type "Content-Type."
        INTEGER byte_size "Размер файла."
        TEXT file_sha256 "SHA-256 файла."
        TEXT local_path "Локальный путь."
        TEXT error "Код ошибки."
        TEXT provider "Провайдер скачивания."
    }
    producer_registry {
        INTEGER source_id FK "Источник-производитель."
        TEXT program_key UK "Ключ программы (fiverr_search/fiverr_gig_details/…)."
        TEXT origin_family "Семейство происхождения."
        TEXT registered_at "Момент регистрации."
        TEXT identity_basis "Основание привязки (explicit_program_registration и др.)."
    }
    producer_rules {
        TEXT scope "Область правила."
        TEXT kind "Тип наблюдения/запуска."
        INTEGER producer_source_id FK "Производитель по умолчанию."
    }
    run_producers {
        TEXT run_id FK "Запуск."
        INTEGER producer_source_id FK "Производитель."
        TEXT registered_at "Момент привязки."
        TEXT identity_basis "Основание привязки."
    }
    observation_producers {
        TEXT observation_id FK "Наблюдение."
        INTEGER producer_source_id FK "Производитель."
        TEXT registered_at "Момент привязки."
        TEXT identity_basis "Основание привязки."
    }
    download_event_producers {
        TEXT download_id FK "Событие скачивания."
        INTEGER producer_source_id FK "Производитель."
        TEXT registered_at "Момент привязки."
        TEXT identity_basis "Основание привязки."
    }
    fiverr_campaigns {
        TEXT id "SHA-256 сериализованного плана."
        TEXT plan_json "План кампании в JSON."
        REAL created_at "Момент создания (unix time)."
    }
    fiverr_ranking_pages {
        TEXT campaign_id FK "Кампания."
        INTEGER task_id FK "Задача очереди."
        TEXT run_id FK, UK "Запуск."
        INTEGER page "Номер страницы."
        TEXT url "URL страницы."
        TEXT sha256 "SHA-256 тела ответа."
        REAL fetched_at "Момент получения (unix)."
        INTEGER reported_total "Заявленный итог (nullable)."
        INTEGER has_more "Признак продолжения."
        TEXT next_url "URL следующей страницы."
        INTEGER hit_count "Число хитов на странице."
    }
    fiverr_ranking_hits {
        TEXT campaign_id "Кампания."
        INTEGER task_id "Задача страницы."
        INTEGER position_on_page "Позиция."
        TEXT gig_id "ID гига."
        TEXT source_path "Путь к карточке в payload."
        TEXT source_json "Исходная карточка в JSON."
    }
    fiverr_category_scopes {
        TEXT scope_id "SHA-256 списка категорий."
        TEXT collection_id "Идентификатор коллекции."
        TEXT categories_json "Выбранные категории в JSON."
    }
    fiverr_category_scope_roots {
        TEXT scope_id FK "Область."
        TEXT run_id FK "Корневой запуск."
    }
    fiverr_category_scope_tasks {
        TEXT scope_id FK "Область."
        INTEGER task_id FK "Задача очереди."
    }
    fiverr_category_scope_links {
        TEXT scope_id FK "Область."
        INTEGER parent_task_id FK "Родительская задача."
        INTEGER child_task_id FK "Порождённая задача."
    }
    fiverr_category_scope_expansions {
        TEXT scope_id FK "Область."
        INTEGER task_id FK "Задача."
        TEXT response_sha256 "SHA-256 тела развёрнутого ответа."
    }
    catalogue_network_retries {
        INTEGER task_id FK "Задача очереди."
        INTEGER attempts "Число попыток."
        REAL ready_at "Момент готовности к повтору (unix)."
    }
    search_queries {
        INTEGER query_id "source_id источника."
        TEXT query_text "Текст запроса (name)."
    }
    search_runs {
        TEXT run_id "Запуск."
        INTEGER source_id "Источник."
        TEXT created_at "Момент создания."
        TEXT config_json "Конфигурация."
        TEXT provider "Провайдер из config."
        TEXT status_json "Последний статус."
        TEXT complete "Признак завершённости."
        TEXT stop_reason "Причина остановки."
    }
    query_gigs {
        TEXT query_text "Текст запроса."
        TEXT run_id "Запуск поиска."
        TEXT fetched_at "Момент получения страницы."
        INTEGER page "Номер страницы."
        INTEGER position_on_page "Позиция."
        TEXT gig_id "ID гига."
        TEXT gig_row_id "Строка gigs."
        TEXT details_url "URL деталей."
        INTEGER complete "Полнота запуска."
        INTEGER included "Входит ли страница в собранные."
    }
    source_observations {
        INTEGER source_id "Источник."
        TEXT gig_id "ID гига."
        TEXT gig_row_id "Строка gigs."
        TEXT observation_id "Наблюдение."
        TEXT observation_type "Тип наблюдения."
        TEXT observed_at "Момент наблюдения."
        TEXT loaded_at "Момент записи."
        TEXT provider "Провайдер."
        TEXT payload_json "Payload гига."
        TEXT context_json "Контекст наблюдения."
    }
    gig_sources {
        INTEGER source_id "Источник."
        TEXT gig_id "ID гига."
        TEXT first_observed_at "Первое наблюдение."
        TEXT last_observed_at "Последнее наблюдение."
        INTEGER observations_count "Число наблюдений."
    }
    record_sources {
        TEXT table_name "Имя таблицы."
        TEXT record_id "ID строки."
        INTEGER source_id "Источник."
        TEXT observed_at "Момент наблюдения."
        TEXT loaded_at "Момент записи."
        TEXT source_type "Тип источника."
        TEXT source_name "Имя источника."
        TEXT provenance_description "Описание происхождения."
    }
    observation_provenance {
        INTEGER producer_source_id "Производитель."
        TEXT origin_family "Семейство происхождения."
        TEXT program_key "Ключ программы."
        TEXT producer_name "Имя производителя."
        TEXT producer_description "Описание производителя."
        TEXT producer_link_registered_at "Момент привязки."
        TEXT producer_identity_basis "Основание привязки."
    }
    gig_provenance {
        INTEGER context_source_id "Источник контекста."
        INTEGER producer_source_id "Производитель."
        TEXT origin_family "Семейство происхождения."
        TEXT program_key "Ключ программы."
        TEXT producer_name "Имя производителя."
        TEXT producer_description "Описание производителя."
        TEXT observed_at "Момент наблюдения."
        TEXT loaded_at "Момент записи."
        TEXT run_id "Запуск."
        TEXT producer_identity_basis "Основание привязки."
    }
    record_producer_sources {
        TEXT table_name "Имя таблицы."
        TEXT record_id "ID записи."
        INTEGER producer_source_id "Производитель."
        TEXT producer_name "Имя производителя."
        TEXT provenance_description "Описание производителя."
        TEXT origin_family "Семейство происхождения."
        TEXT program_key "Ключ программы."
    }
    ContractKind
    ObservationKind
    MediaScope
    MediaKind
    CategoryRole
    TaskStatus
    RunStatus
    DownloadStatus
    SourceType
    ProducerKey
    ProviderName
    OriginFamily
    ProducerRuleScope
    RunKind
    IdentityBasis
    CampaignFilter
    CampaignSort
    Record {
        str id "Идентификатор записи (gig id или username:project_id)."
        str kind "Тип записи (gig/portfolio_project/seller_portfolio)."
        str title "Заголовок."
        str url "Канонический URL."
        str description "Текстовое описание (по умолчанию '')."
        str | None published_at "Дата публикации (опционально)."
        dict data "Нормализованная проекция/исходные данные."
    }
    Request {
        str url "URL следующего запроса."
        str kind "Тип запроса (listing/detail)."
    }
    Page {
        list[Record] records "Записи страницы."
        list[Request] followups "Следующие запросы."
        bool complete "Признак полноты страницы."
    }
    ParseError
    BlockedError
    PageError
    GigDetailModel {
        str id "Нативный gigId (строкой)."
        str title "Заголовок гига."
        str | None seller_id "sellerId продавца."
        str | None username "Имя пользователя продавца."
        list[ReviewProjection] reviews "Нормализованные отзывы."
        list[MediaProjection] media "Медиа-элементы (галерея + портфолио)."
        GigProjection projection "Детальная проекция."
    }
    GigProjection {
        SellerProjection seller "Проекция продавца."
        list[CategoryProjection] categories "Категории с ролями."
        object | None packages "Пакеты цен из payload."
        list[ReviewProjection] reviews "Нормализованные отзывы."
        bool reviews_complete "Полнота отзывов (False при частичном сборе)."
        list[MediaReference] media_references "Все медиа-ссылки с областью."
        bool original_media_complete "Полнота исходных медиа."
        str source_format "'perseus-initial-props'."
        PortfolioSummary portfolio "Сводка портфолио (если include_portfolio)."
    }
    SellerProjection {
        str | None id "sellerId."
        str | None username "Имя пользователя."
        dict source "Исходный объект seller."
    }
    CategoryProjection {
        str id "Нативный ID категории."
        str | None name "Название категории."
        str | None parent_id "Родительский ID (иерархия)."
        str role "Роль: categoryId/subCategoryId/nestedSubCategoryId."
    }
    ReviewProjection {
        str | None id "Нативный ID отзыва."
        str | None author "Имя автора (username)."
        float | None rating "Оценка 0..5."
        str | None comment "Текст отзыва."
        str | int | float | None created_at "Дата создания."
        dict source "Исходный объект отзыва."
    }
    MediaProjection {
        int position "Позиция (1-based)."
        str scope "Область: gig_gallery/delivered_work/seller_portfolio/…"
        str | None kind "Тип медиа."
        dict source "Исходный слайд/объект."
        list[MediaReference] references "Наблюдаемые URL-ссылки."
        str | None identity_path "Путь идентичности (для портфолио)."
    }
    MediaReference {
        str url "URL."
        str source_path "Путь к полю в исходном payload."
        bool requires_resolution "Содержит ли URL PLACEHOLDER."
        str | None scope "Область (в проекциях)."
        bool | None downloaded "Признак скачанности (в проекциях)."
    }
    PortfolioSummary {
        int | None projects_count "Число проектов."
        int observed_projects "Наблюдаемых проектов."
        dict reported_counts "Счётчики из разных блоков."
        bool count_conflict "Конфликт счётчиков."
        list[str] next_project_ids "ID следующих (незагруженных) проектов."
        bool projects_complete "Полнота перечисления проектов."
        bool complete "Полнота + пусто."
        str scope "'embedded_project_previews'."
    }
    CardEntry {
        int page "Номер страницы."
        int position_on_page "Позиция на странице."
        str | int gig_id "ID гига."
        str details_url "Канонический URL деталей."
        str title "Заголовок."
        str | None seller_name "Имя продавца."
        str field_profile "'minimal-v1'."
        dict source "Исходная карточка."
        str source_path "Путь к карточке в payload."
    }
    CardFields {
        dict seller "Поля продавца (seller_id, seller_name, seller_level, seller_country, seller_rating, seller_online, is_pro)."
        object price "price_i."
        object packages "Пакеты."
        object gig_rating "buying_review_rating."
        object review_count "buying_review_rating_count."
        int position_on_page "Позиция."
        list[MediaReference] media_references "Медиа карточки."
        dict categories "category_id/sub_category_id/nested_sub_category_id."
    }
    ListingFields {
        object placement_type "type."
        object category_id "category_id."
        object subcategory_id "sub_category_id."
        object seller_country "seller_country."
        object seller_level "seller_level."
        object seller_display_name "seller_display_name."
        object avatar_url "seller_img."
        object price "price_i."
        object currency "currency."
        object rating "buying_review_rating."
        object reviews "buying_review_rating_count."
        object seller_rating "seller_rating."
        object is_pro "is_pro."
        object is_featured "is_featured."
        object is_fiverr_choice "is_fiverr_choice."
        object seller_id "seller_id."
        object seller_online "seller_online."
        object seller_unavailable "is_seller_unavailable."
        object seller_languages "seller_languages."
        object gig_status "status."
        object nested_subcategory_id "nested_sub_category_id."
        object description "description."
        object offer_consultation "offer_consultation."
        object hourly_rate_raw "hourly_rate."
        object package_count "num_of_packages."
        object selected_package_id "package_i."
        object extra_fast "extra_fast."
        object packages "packages."
        object recurring_options "recurring_options."
        object has_recurring_option "has_recurring_option."
        object metadata "metadata."
        object choice_eligibilities "choice_eligibilities."
        str | None seller_url "Канонический URL продавца."
        object recommended_package "Рекомендованный пакет."
        dict media "assets/attachments/filtered_delivery_attachments."
    }
    ListingModel {
        list[CardEntry] entries "Карточки выдачи."
        bool has_more "Признак продолжения."
        dict attrs "listingAttributes."
        dict raw "rawListingData."
        list listings "Список секций listings."
        dict pagination "Пагинация (total/page_size/page/offset)."
    }
    RawGigEnvelope {
        int schema_version "Версия контракта."
        str kind "Тип конверта."
        bool ok "Признак успеха."
        str acquisition_id "Идентификатор получения."
        str url "Канонический URL гига."
        str observed_at "ISO-8601 момент наблюдения."
        str provider "Провайдер (hub)."
        object | None payload "Извлечённый JSON гига."
        dict transport "HTTP-статус, заголовки, credits."
        str | None error "Код ошибки при неудаче."
        str fetch_state "started/received/finished."
        str | None raw_file "Путь к HTML при archive."
        str | None failure_stage "Этап сбоя."
        dict | None exception "Безопасные детали исключения."
    }
    ParsedGigEnvelope {
        int schema_version "Версия контракта."
        str kind "Тип конверта."
        bool ok "Признак успеха."
        str acquisition_id "Идентификатор получения."
        str url "URL гига."
        str observed_at "Момент наблюдения."
        str provider "Провайдер."
        int parser_version "Версия парсера (1/2/3)."
        RawGigEnvelope raw "Вложенный сырой конверт."
        dict[str,list[dict]] tables "Строки всех таблиц v6 (ключи TABLE_COLUMNS)."
    }
    SavedGigReceipt {
        int schema_version "Версия."
        str kind "Тип."
        bool ok "Признак успеха."
        str database "Абсолютный путь БД."
        str observation_id "ID наблюдения."
        str gig_row_id "identity(observation_id,'gig')."
        int source_id "ID источника."
        str | None run_id "Запуск."
        bool added "Добавлена ли запись."
        str url "URL гига."
        str observed_at "Момент наблюдения."
        str acquisition_id "ID получения."
        str gig_id "Нативный gigId."
        str parsed_file "Путь к parsed-файлу."
    }
    SearchResultEnvelope {
        int schema_version "Версия."
        str kind "Тип."
        bool ok "Признак успеха."
        list results "Строки карточек (minimal-v1)."
        dict status "Статус поиска (complete/stop_reason/positions/…)."
        str run_directory "Каталог запуска."
    }
    PipelineResultEnvelope {
        int schema_version "Версия."
        str kind "Тип."
        bool ok "Признак успеха."
        bool complete "Полнота."
        bool selected_complete "Полнота выбранных."
        str | None error "Код ошибки."
        str query "Запрос."
        str database "БД."
        str collection_id "ID коллекции (run_id)."
        str run_directory "Каталог запуска."
        bool search_complete "Полнота поиска."
        str | None search_end_reason "Причина окончания поиска."
        int search_positions "Число позиций."
        int gig_limit "Лимит гигов."
        int saved_gigs "Сохранено гигов."
        bool media_downloaded "Скачаны ли медиа."
        dict detail_cost "Стоимость деталей."
        str updated_at "Момент обновления."
    }
    BulkDetailsResultEnvelope {
        int schema_version "Версия."
        str kind "Тип."
        str collection_id "ID коллекции."
        str | None card_collection_id "ID коллекции карточек."
        str database "БД."
        str run_directory "Каталог."
        int items_total "Всего item-ов."
        int saved_gigs "Сохранено."
        int failed_gigs "Ошибок."
        int unavailable_gigs "Недоступных."
        int pending_gigs "Ожидающих."
        int deferred_gigs "Отложенных."
        int requests_reserved "Забронировано запросов."
        int max_requests "Лимит запросов."
        int workers "Используемые workers."
        int configured_workers "Настроенные workers."
        dict execution "Операционные настройки."
        int queue_capacity "Ёмкость очереди."
        dict policy "Политика сбоев."
        dict health "Снимок Health."
        bool complete "Полнота."
        bool finished "Завершено ли."
        bool ok "Признак успеха."
        str stop_reason "Причина остановки."
        str | None error "Фатальная ошибка."
        float elapsed_seconds "Время выполнения."
        str updated_at "Момент обновления."
    }
    MediaResultEnvelope {
        int schema_version "Версия."
        str kind "Тип."
        str namespace "gig/portfolio."
        bool ok "Полнота."
        list requested_observations "Запрошенные наблюдения."
        int selected_links "Выбрано ссылок."
        int selected_unique_urls "Уникальных URL."
        int processed_unique_urls "Обработано URL."
        int quarantined_unique_urls "Карантинных URL."
        bool file_limit_reached "Достигнут лимит файлов."
        int received_bytes "Получено байт."
        int network_requests "Сетевых запросов."
        bool reuse_existing "Переиспользование."
        bool complete "Полнота."
        str | None stop_reason "Причина остановки."
        list events "События скачивания."
    }
    CategoryPageResult {
        int schema_version "Версия."
        str kind "Тип."
        str field_profile "Профиль полей."
        str category_path "Путь категории."
        int page "Номер страницы."
        bool has_more "Признак продолжения."
        int | None next_offset "Следующий offset."
        int | None num_found "Заявленное число."
        dict category_ids "ID категорий."
        list breadcrumbs "Хлебные крошки."
        list gigs "Минимальные строки карточек."
    }
    CampaignPlan {
        int schema_version "Версия."
        str kind "Тип."
        str root "Корень (categories/video-animation)."
        list[str] categories "Выбранные подкатегории (4 сегмента)."
        list[dict] slices "Срезы: category_path/filter_name/filter_value/sort/url."
    }
    CampaignParser {
        str NAME "parser.NAME = 'fiverr'."
        tuple DOMAINS "parser.DOMAINS."
        dict rows "Срезы плана по ключу (category_path, filter, sort)."
    }
```

---

## Справочник сущностей и полей

### sources

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Реестр источников данных: поисковые запросы, URL гигов, парсеры, импорты и внешние наборы. Каждый источник имеет стабильный составной ключ source_key = json([source_type, key]).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| source_id | `INTEGER` | PK | Внутренний числовой идентификатор источника. |
| source_key | `TEXT` | NOT NULL UNIQUE | Стабильный составной ключ (JSON-кодированный [source_type, key]). |
| source_type | `TEXT` | NOT NULL | Тип источника (parser, search_query, gig_url, gig_url_list, catalogue, external_dataset, file_import, manual). |
| name | `TEXT` | NOT NULL | Человекочитаемое имя источника. |
| locator | `TEXT` |  | Локатор (URL или путь), если применимо. |
| metadata_json | `TEXT` | NOT NULL CHECK(json_valid(metadata_json)) | Произвольные метаданные в JSON. |
| provenance_description | `TEXT` | NOT NULL CHECK(length(trim(provenance_description))>0) | Обязательное описание происхождения и назначения. |
| created_at | `TEXT` |  | ISO-8601 момент регистрации источника. |

### source_notes

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Текстовые заметки к источникам данных.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| note_id | `TEXT` | PK | Идентификатор заметки. |
| source_id | `INTEGER` | NOT NULL FK→sources(source_id) | Источник, к которому относится заметка. |
| created_at | `TEXT` | NOT NULL | Момент создания заметки. |
| body | `TEXT` | NOT NULL CHECK(length(trim(body))>0) | Текст заметки. |

### collection_runs

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Один запуск сбора (поиск, категория, pipeline, bulk_details, details, catalogue, import).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| run_id | `TEXT` | PK | Идентификатор запуска. |
| source_id | `INTEGER` | NOT NULL FK→sources(source_id) | Источник данных запуска. |
| kind | `TEXT` | NOT NULL | Тип запуска (search/category/pipeline/bulk_details/details/catalogue/import и др.). |
| created_at | `TEXT` |  | Момент создания запуска. |
| config_json | `TEXT` | NOT NULL CHECK(json_valid(config_json)) | Конфигурация запуска в JSON. |
| loaded_at | `TEXT` | NOT NULL | Момент записи в БД. |

### run_events

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

События статуса запуска (append-only, без обновлений).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| event_seq | `INTEGER` | PK | Монотонный порядковый номер события. |
| event_id | `TEXT` | NOT NULL UNIQUE | Уникальный идентификатор события (content hash). |
| run_id | `TEXT` | NOT NULL FK→collection_runs(run_id) | Запуск, к которому относится событие. |
| logged_at | `TEXT` | NOT NULL | Момент логирования. |
| status_json | `TEXT` | NOT NULL CHECK(json_valid(status_json)) | Снимок статуса в JSON. |

### attempt_events

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Неизменяемые записи об отдельных HTTP-попытках/бронированиях запросов.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| event_id | `TEXT` | PK | Идентификатор события попытки. |
| run_id | `TEXT` | NOT NULL FK→collection_runs(run_id) | Запуск, к которому относится попытка. |
| record_key | `TEXT` | NOT NULL | Ключ записи (имя файла/индекс). |
| logged_at | `TEXT` | NOT NULL | Момент логирования. |
| record_json | `TEXT` | NOT NULL CHECK(json_valid(record_json)) | Содержимое попытки в JSON. |

### observations

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Центральная таблица наблюдений: неизменяемые снимки полученных payload-ов с хешем и контекстом. Платформенные ID никогда не идентифицируют строки хранилища.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| observation_id | `TEXT` | PK | Уникальный acquisition id наблюдения. |
| source_id | `INTEGER` | NOT NULL FK→sources(source_id) | Источник данных наблюдения. |
| kind | `TEXT` | NOT NULL | Тип наблюдения (gig_detail, search_page, category_page, portfolio_project, gig_availability, gig_collection_failure, external_record и др.). |
| observed_at | `TEXT` |  | Момент фактического наблюдения. |
| loaded_at | `TEXT` | NOT NULL | Момент записи в БД. |
| source_url | `TEXT` |  | URL источника. |
| provider | `TEXT` |  | Транспортный провайдер. |
| run_id | `TEXT` | FK→collection_runs(run_id) | Запуск, породивший наблюдение. |
| context_json | `TEXT` | NOT NULL CHECK(json_valid(context_json)) | Контекст сбора в JSON. |
| payload_sha256 | `TEXT` | NOT NULL | SHA-256 сериализованного payload. |
| payload_json | `TEXT` | NOT NULL CHECK(json_valid(payload_json)) | Неизменяемый payload в JSON. |

### users

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Пользователи Fiverr (авторы отзывов и продавцы), спроецированные из наблюдения.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| row_id | `TEXT` | PK | Детерминированный идентификатор строки identity(observation_id, path). |
| observation_id | `TEXT` | NOT NULL FK→observations(observation_id) UNIQUE(row_id,observation_id) | Наблюдение-владелец строки. |
| platform_user_id | `TEXT` |  | Нативный ID пользователя на платформе. |
| username | `TEXT` |  | Имя пользователя Fiverr. |
| raw_json | `TEXT` | NOT NULL CHECK(json_valid(raw_json)) | Исходный объект пользователя в JSON. |

### sellers

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Профили продавцов, связанные с пользователями и гигами.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| row_id | `TEXT` | PK | identity(observation_id, 'seller') и др. детерминированные пути. |
| observation_id | `TEXT` | NOT NULL FK→observations(observation_id) UNIQUE(row_id,observation_id) | Наблюдение-владелец. |
| seller_id | `TEXT` |  | Нативный sellerId платформы. |
| user_row_id | `TEXT` | FK→users(row_id) FK(user_row_id,observation_id)→users | Связанная строка пользователя. |
| raw_json | `TEXT` | NOT NULL CHECK(json_valid(raw_json)) | Исходные данные продавца в JSON. |

### gigs

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Гиги Fiverr: идентификатор, продавец, URL, заголовок, пакеты и исходный payload.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| row_id | `TEXT` | PK | identity(observation_id, 'gig'). |
| observation_id | `TEXT` | NOT NULL FK→observations(observation_id) UNIQUE(row_id,observation_id) | Наблюдение-владелец. |
| gig_id | `TEXT` |  | Нативный gigId платформы. |
| seller_row_id | `TEXT` | FK→sellers(row_id) FK(seller_row_id,observation_id)→sellers | Связанный продавец. |
| details_url | `TEXT` |  | Канонический URL страницы гига. |
| title | `TEXT` |  | Заголовок гига. |
| packages_json | `TEXT` | CHECK(packages_json IS NULL OR json_valid(packages_json)) | Пакеты цен в JSON (nullable). |
| raw_json | `TEXT` | NOT NULL CHECK(json_valid(raw_json)) | Полный исходный payload гига в JSON. |

### categories

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Категории/подкатегории гига с иерархией через parent_row_id.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| row_id | `TEXT` | PK | identity(observation_id, 'category', role). |
| observation_id | `TEXT` | NOT NULL FK→observations(observation_id) UNIQUE(row_id,observation_id) | Наблюдение-владелец. |
| category_id | `TEXT` |  | Нативный ID категории. |
| parent_row_id | `TEXT` | FK→categories(row_id) FK(parent_row_id,observation_id)→categories | Родительская категория в иерархии. |
| name | `TEXT` |  | Название категории. |
| raw_json | `TEXT` | NOT NULL CHECK(json_valid(raw_json)) | Исходные данные категории в JSON. |

### gig_categories

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Связь «гиг — категория» с ролью категории (categoryId/subCategoryId/nestedSubCategoryId).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| row_id | `TEXT` | PK | identity(category_row_id, 'link'). |
| observation_id | `TEXT` | NOT NULL FK→observations(observation_id) | Наблюдение-владелец. |
| gig_row_id | `TEXT` | NOT NULL FK→gigs(row_id) FK(gig_row_id,observation_id)→gigs | Гиг. |
| category_row_id | `TEXT` | NOT NULL FK→categories(row_id) FK(category_row_id,observation_id)→categories | Категория. |
| role | `TEXT` | NOT NULL | Роль категории: category_id/sub_category_id/nested_sub_category_id. |

### reviews

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Отзывы о гиге: рейтинг, дата, автор и исходный объект.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| row_id | `TEXT` | PK | identity(observation_id, 'reviews[index]'). |
| observation_id | `TEXT` | NOT NULL FK→observations(observation_id) | Наблюдение-владелец. |
| review_id | `TEXT` |  | Нативный ID отзыва. |
| gig_row_id | `TEXT` | NOT NULL FK→gigs(row_id) FK(gig_row_id,observation_id)→gigs | Гиг, к которому относится отзыв. |
| author_row_id | `TEXT` | FK→users(row_id) FK(author_row_id,observation_id)→users | Автор отзыва. |
| rating | `REAL` |  | Оценка от 0 до 5. |
| created_at | `TEXT` |  | Дата создания отзыва. |
| raw_json | `TEXT` | NOT NULL CHECK(json_valid(raw_json)) | Исходный объект отзыва в JSON. |

### media

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Медиа-элементы гига (галерея, delivered work, портфолио) с областью и типом.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| row_id | `TEXT` | PK | identity(observation_id, path). |
| observation_id | `TEXT` | NOT NULL FK→observations(observation_id) UNIQUE(row_id,observation_id) | Наблюдение-владелец. |
| gig_row_id | `TEXT` | NOT NULL FK→gigs(row_id) FK(gig_row_id,observation_id)→gigs | Гиг-владелец медиа. |
| position | `INTEGER` |  | Позиция в галерее (1-based). |
| scope | `TEXT` | NOT NULL | Область медиа: gig_gallery/delivered_work/seller_portfolio/… |
| kind | `TEXT` |  | Тип медиа (image/video/project_preview/…). |
| raw_json | `TEXT` | NOT NULL CHECK(json_valid(raw_json)) | Исходный слайд/элемент в JSON. |

### media_links

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Наблюдаемые URL-варианты медиа (src/thumbnail/videoSrc/media…).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| row_id | `TEXT` | PK | identity(media_row_id, field). |
| observation_id | `TEXT` | NOT NULL FK→observations(observation_id) UNIQUE(row_id,observation_id) | Наблюдение-владелец. |
| media_row_id | `TEXT` | NOT NULL FK→media(row_id) FK(media_row_id,observation_id)→media | Медиа-элемент-владелец. |
| url | `TEXT` | NOT NULL | Наблюдаемый URL. |
| source_path | `TEXT` | NOT NULL | Путь к полю в исходном payload. |
| requires_resolution | `INTEGER` | NOT NULL CHECK(requires_resolution IN(0,1)) | Требует ли URL разрешения PLACEHOLDER. |

### download_events

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Неизменяемые события скачивания файлов по media_links.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| download_id | `TEXT` | PK | UUID события скачивания. |
| observation_id | `TEXT` | NOT NULL FK→observations(observation_id) | Наблюдение-владелец. |
| media_link_id | `TEXT` | NOT NULL FK→media_links(row_id) FK(media_link_id,observation_id)→media_links | Скачиваемая ссылка. |
| started_at | `TEXT` | NOT NULL | Начало скачивания. |
| finished_at | `TEXT` | NOT NULL | Завершение скачивания. |
| status | `TEXT` | NOT NULL | downloaded/reused_in_run/reused_cached/failed. |
| http_status | `INTEGER` |  | HTTP-код ответа. |
| content_type | `TEXT` |  | Content-Type тела. |
| byte_size | `INTEGER` |  | Размер файла в байтах. |
| file_sha256 | `TEXT` |  | SHA-256 файла. |
| local_path | `TEXT` |  | Локальный путь сохранённого файла. |
| error | `TEXT` |  | Код ошибки при неудаче. |
| provider | `TEXT` | NOT NULL | Провайдер скачивания (hub_cdn/local_cache). |

### search_pages

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Страницы поисковой выдачи: номер страницы и признак продолжения.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| observation_id | `TEXT` | PK FK→observations(observation_id) | Наблюдение страницы поиска. |
| run_id | `TEXT` | NOT NULL FK→collection_runs(run_id) UNIQUE(run_id,page) | Поисковый запуск. |
| page | `INTEGER` | NOT NULL CHECK(page>0) | Номер страницы. |
| has_more | `INTEGER` | NOT NULL CHECK(has_more IN(0,1)) | Есть ли следующие страницы. |

### search_hits

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

Позиции гигов на страницах поиска (с разделением по секциям search/recommendation).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| row_id | `TEXT` | PK | identity(observation_id, path, 'hit'). |
| observation_id | `TEXT` | NOT NULL FK→observations(observation_id) | Наблюдение страницы поиска. |
| gig_row_id | `TEXT` | NOT NULL FK→gigs(row_id) FK(gig_row_id,observation_id)→gigs | Гиг на позиции. |
| position_on_page | `INTEGER` |  | Позиция на странице. |
| source_path | `TEXT` |  | Путь к исходной карточке в payload. |
| section | `TEXT` | NOT NULL | Секция: search/recommendation. |

### portfolio_projects

**Вид:** таблица (SQLite) · **Источник:** `fiverr/resources.py`

Проекты портфолио продавца, сохранённые рядом с гигами.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| row_id | `TEXT` | PK | identity(observation_id, 'portfolio_project'). |
| observation_id | `TEXT` | NOT NULL FK→observations(observation_id) UNIQUE(row_id,observation_id) | Наблюдение проекта. |
| username | `TEXT` | NOT NULL | Имя продавца. |
| project_id | `TEXT` | NOT NULL | Нативный ID проекта. |
| title | `TEXT` | NOT NULL | Заголовок проекта. |
| content_complete | `INTEGER` | NOT NULL | Полнота содержимого (0/1). |
| raw_json | `TEXT` | NOT NULL CHECK(json_valid(raw_json)) | Исходный проект в JSON. |

### portfolio_media

**Вид:** таблица (SQLite) · **Источник:** `fiverr/resources.py`

Медиа-узлы проекта портфолио (вложения по item-узлам).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| row_id | `TEXT` | PK | identity(observation_id, 'items.nodes[i]'). |
| observation_id | `TEXT` | NOT NULL FK→observations(observation_id) UNIQUE(row_id,observation_id) | Наблюдение проекта. |
| project_id | `TEXT` | NOT NULL FK(project_id,observation_id)→portfolio_projects | Проект-владелец. |
| position | `INTEGER` |  | Позиция узла (1-based). |
| scope | `TEXT` | NOT NULL | Область (seller_portfolio_project). |
| kind | `TEXT` |  | Content-Type вложения. |
| raw_json | `TEXT` | NOT NULL CHECK(json_valid(raw_json)) | Исходный узел в JSON. |

### portfolio_media_links

**Вид:** таблица (SQLite) · **Источник:** `fiverr/resources.py`

URL-варианты медиа проекта портфолио (previewUrl/mediaUrl/pdfOpenUrl).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| row_id | `TEXT` | PK | identity(media_row_id, field). |
| observation_id | `TEXT` | NOT NULL FK→observations(observation_id) | Наблюдение проекта. |
| media_row_id | `TEXT` | NOT NULL FK(media_row_id,observation_id)→portfolio_media | Медиа-узел-владелец. |
| url | `TEXT` | NOT NULL | Наблюдаемый URL. |
| source_path | `TEXT` | NOT NULL | Путь к полю вложения. |
| requires_resolution | `INTEGER` | NOT NULL | Требует ли URL разрешения. |

### portfolio_download_events

**Вид:** таблица (SQLite) · **Источник:** `fiverr/resources.py`

События скачивания файлов портфолио.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| download_id | `TEXT` | PK | UUID события. |
| observation_id | `TEXT` | NOT NULL FK→observations(observation_id) | Наблюдение проекта. |
| media_link_id | `TEXT` | NOT NULL FK→portfolio_media_links(row_id) | Скачиваемая ссылка. |
| started_at | `TEXT` | NOT NULL | Начало. |
| finished_at | `TEXT` | NOT NULL | Завершение. |
| status | `TEXT` | NOT NULL | Статус скачивания. |
| http_status | `INTEGER` |  | HTTP-код. |
| content_type | `TEXT` |  | Content-Type. |
| byte_size | `INTEGER` |  | Размер файла. |
| file_sha256 | `TEXT` |  | SHA-256 файла. |
| local_path | `TEXT` |  | Локальный путь. |
| error | `TEXT` |  | Код ошибки. |
| provider | `TEXT` | NOT NULL | Провайдер скачивания. |

### producer_registry

**Вид:** таблица (SQLite) · **Источник:** `fiverr/producer_registry.py`

Реестр производителей данных: сопоставляет source_id с program_key и происхождением.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| source_id | `INTEGER` | PK FK→sources(source_id) | Источник-производитель. |
| program_key | `TEXT` | UNIQUE | Ключ программы (fiverr_search/fiverr_gig_details/…). |
| origin_family | `TEXT` | NOT NULL CHECK(origin_family IN('parsing','downloaded_dataset','manual_or_unknown')) | Семейство происхождения. |
| registered_at | `TEXT` | NOT NULL | Момент регистрации. |
| identity_basis | `TEXT` | NOT NULL | Основание привязки (explicit_program_registration и др.). |

### producer_rules

**Вид:** таблица (SQLite) · **Источник:** `fiverr/producer_registry.py`

Правила автоматического отнесения наблюдений/запусков к производителям.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| scope | `TEXT` | NOT NULL CHECK(scope IN('observation','run')) | Область правила. |
| kind | `TEXT` | NOT NULL PK(scope,kind) | Тип наблюдения/запуска. |
| producer_source_id | `INTEGER` | NOT NULL FK→producer_registry(source_id) | Производитель по умолчанию. |

### run_producers

**Вид:** таблица (SQLite) · **Источник:** `fiverr/producer_registry.py`

Привязка запуска сбора к производителю данных.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| run_id | `TEXT` | PK FK→collection_runs(run_id) | Запуск. |
| producer_source_id | `INTEGER` | NOT NULL FK→producer_registry(source_id) | Производитель. |
| registered_at | `TEXT` | NOT NULL | Момент привязки. |
| identity_basis | `TEXT` | NOT NULL | Основание привязки. |

### observation_producers

**Вид:** таблица (SQLite) · **Источник:** `fiverr/producer_registry.py`

Привязка наблюдения к производителю данных.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| observation_id | `TEXT` | PK FK→observations(observation_id) | Наблюдение. |
| producer_source_id | `INTEGER` | NOT NULL FK→producer_registry(source_id) | Производитель. |
| registered_at | `TEXT` | NOT NULL | Момент привязки. |
| identity_basis | `TEXT` | NOT NULL | Основание привязки. |

### download_event_producers

**Вид:** таблица (SQLite) · **Источник:** `fiverr/producer_registry.py`

Привязка события скачивания к производителю (медиа-загрузчик).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| download_id | `TEXT` | PK FK→download_events(download_id) | Событие скачивания. |
| producer_source_id | `INTEGER` | NOT NULL FK→producer_registry(source_id) | Производитель. |
| registered_at | `TEXT` | NOT NULL | Момент привязки. |
| identity_basis | `TEXT` | NOT NULL | Основание привязки. |

### fiverr_campaigns

**Вид:** таблица (SQLite) · **Источник:** `fiverr/rankings.py`

Кампания ранжирования: детерминированный id плана и его JSON.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `TEXT` | PK | SHA-256 сериализованного плана. |
| plan_json | `TEXT` | NOT NULL | План кампании в JSON. |
| created_at | `REAL` | NOT NULL | Момент создания (unix time). |

### fiverr_ranking_pages

**Вид:** таблица (SQLite) · **Источник:** `fiverr/rankings.py`

Сохранённые страницы выдачи в рамках кампании ранжирования.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| campaign_id | `TEXT` | NOT NULL FK→fiverr_campaigns(id) PK(campaign_id,task_id) | Кампания. |
| task_id | `INTEGER` | NOT NULL FK→tasks(id) PK(campaign_id,task_id) | Задача очереди. |
| run_id | `TEXT` | NOT NULL FK→runs(id) UNIQUE(campaign_id,run_id,page) | Запуск. |
| page | `INTEGER` | NOT NULL | Номер страницы. |
| url | `TEXT` | NOT NULL | URL страницы. |
| sha256 | `TEXT` | NOT NULL | SHA-256 тела ответа. |
| fetched_at | `REAL` | NOT NULL | Момент получения (unix). |
| reported_total | `INTEGER` |  | Заявленный итог (nullable). |
| has_more | `INTEGER` | NOT NULL | Признак продолжения. |
| next_url | `TEXT` |  | URL следующей страницы. |
| hit_count | `INTEGER` | NOT NULL | Число хитов на странице. |

### fiverr_ranking_hits

**Вид:** таблица (SQLite) · **Источник:** `fiverr/rankings.py`

Позиции гигов на сохранённых страницах кампании.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| campaign_id | `TEXT` | NOT NULL PK(campaign_id,task_id,position_on_page) | Кампания. |
| task_id | `INTEGER` | NOT NULL PK(campaign_id,task_id,position_on_page) | Задача страницы. |
| position_on_page | `INTEGER` | NOT NULL PK(campaign_id,task_id,position_on_page) | Позиция. |
| gig_id | `TEXT` | NOT NULL | ID гига. |
| source_path | `TEXT` | NOT NULL | Путь к карточке в payload. |
| source_json | `TEXT` | NOT NULL | Исходная карточка в JSON. |

### fiverr_category_scopes

**Вид:** таблица (SQLite) · **Источник:** `fiverr/scope.py`

Область сбора по категориям: детерминированный id набора категорий.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| scope_id | `TEXT` | PK | SHA-256 списка категорий. |
| collection_id | `TEXT` | NOT NULL | Идентификатор коллекции. |
| categories_json | `TEXT` | NOT NULL | Выбранные категории в JSON. |

### fiverr_category_scope_roots

**Вид:** таблица (SQLite) · **Источник:** `fiverr/scope.py`

Корневые запуски (runs) выбранных категорий области.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| scope_id | `TEXT` | NOT NULL FK→fiverr_category_scopes(scope_id) PK(scope_id,run_id) | Область. |
| run_id | `TEXT` | NOT NULL FK→runs(id) PK(scope_id,run_id) | Корневой запуск. |

### fiverr_category_scope_tasks

**Вид:** таблица (SQLite) · **Источник:** `fiverr/scope.py`

Задачи очереди, авторизованные областью.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| scope_id | `TEXT` | NOT NULL FK→fiverr_category_scopes(scope_id) PK(scope_id,task_id) | Область. |
| task_id | `INTEGER` | NOT NULL FK→tasks(id) PK(scope_id,task_id) | Задача очереди. |

### fiverr_category_scope_links

**Вид:** таблица (SQLite) · **Источник:** `fiverr/scope.py`

Связи «родительская задача → порождённый followup» внутри области.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| scope_id | `TEXT` | NOT NULL FK→fiverr_category_scopes(scope_id) PK(scope_id,parent_task_id,child_task_id) | Область. |
| parent_task_id | `INTEGER` | NOT NULL FK→tasks(id) | Родительская задача. |
| child_task_id | `INTEGER` | NOT NULL FK→tasks(id) | Порождённая задача. |

### fiverr_category_scope_expansions

**Вид:** таблица (SQLite) · **Источник:** `fiverr/scope.py`

Развёрнутые (распарсенные) ответы задач области с хешем тела.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| scope_id | `TEXT` | NOT NULL FK→fiverr_category_scopes(scope_id) PK(scope_id,task_id) | Область. |
| task_id | `INTEGER` | NOT NULL FK→tasks(id) PK(scope_id,task_id) | Задача. |
| response_sha256 | `TEXT` | NOT NULL | SHA-256 тела развёрнутого ответа. |

### catalogue_network_retries

**Вид:** таблица (SQLite) · **Источник:** `fiverr/catalogue.py`

Состояние повторных попыток сетевых сбоев задач каталога.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| task_id | `INTEGER` | PK FK→tasks(id) | Задача очереди. |
| attempts | `INTEGER` | NOT NULL | Число попыток. |
| ready_at | `REAL` | NOT NULL | Момент готовности к повтору (unix). |

### search_queries

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

SQL-представление (VIEW): поисковые запросы как источники.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| query_id | `INTEGER` |  | source_id источника. |
| query_text | `TEXT` |  | Текст запроса (name). |

### search_runs

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

SQL-представление (VIEW): запуски поиска с последним статусом.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| run_id | `TEXT` |  | Запуск. |
| source_id | `INTEGER` |  | Источник. |
| created_at | `TEXT` |  | Момент создания. |
| config_json | `TEXT` |  | Конфигурация. |
| provider | `TEXT` |  | Провайдер из config. |
| status_json | `TEXT` |  | Последний статус. |
| complete | `TEXT` |  | Признак завершённости. |
| stop_reason | `TEXT` |  | Причина остановки. |

### query_gigs

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

SQL-представление (VIEW): гиги, найденные по поисковым запросам.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| query_text | `TEXT` |  | Текст запроса. |
| run_id | `TEXT` |  | Запуск поиска. |
| fetched_at | `TEXT` |  | Момент получения страницы. |
| page | `INTEGER` |  | Номер страницы. |
| position_on_page | `INTEGER` |  | Позиция. |
| gig_id | `TEXT` |  | ID гига. |
| gig_row_id | `TEXT` |  | Строка gigs. |
| details_url | `TEXT` |  | URL деталей. |
| complete | `INTEGER` |  | Полнота запуска. |
| included | `INTEGER` |  | Входит ли страница в собранные. |

### source_observations

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

SQL-представление (VIEW): наблюдения гигов с источником.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| source_id | `INTEGER` |  | Источник. |
| gig_id | `TEXT` |  | ID гига. |
| gig_row_id | `TEXT` |  | Строка gigs. |
| observation_id | `TEXT` |  | Наблюдение. |
| observation_type | `TEXT` |  | Тип наблюдения. |
| observed_at | `TEXT` |  | Момент наблюдения. |
| loaded_at | `TEXT` |  | Момент записи. |
| provider | `TEXT` |  | Провайдер. |
| payload_json | `TEXT` |  | Payload гига. |
| context_json | `TEXT` |  | Контекст наблюдения. |

### gig_sources

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

SQL-представление (VIEW): агрегат источников по гигам.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| source_id | `INTEGER` |  | Источник. |
| gig_id | `TEXT` |  | ID гига. |
| first_observed_at | `TEXT` |  | Первое наблюдение. |
| last_observed_at | `TEXT` |  | Последнее наблюдение. |
| observations_count | `INTEGER` |  | Число наблюдений. |

### record_sources

**Вид:** таблица (SQLite) · **Источник:** `fiverr/db/observations.py`

SQL-представление (VIEW): происхождение каждой строки всех таблиц результатов.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| table_name | `TEXT` |  | Имя таблицы. |
| record_id | `TEXT` |  | ID строки. |
| source_id | `INTEGER` |  | Источник. |
| observed_at | `TEXT` |  | Момент наблюдения. |
| loaded_at | `TEXT` |  | Момент записи. |
| source_type | `TEXT` |  | Тип источника. |
| source_name | `TEXT` |  | Имя источника. |
| provenance_description | `TEXT` |  | Описание происхождения. |

### observation_provenance

**Вид:** таблица (SQLite) · **Источник:** `fiverr/producer_registry.py`

SQL-представление (VIEW): наблюдения с данными производителя.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| producer_source_id | `INTEGER` |  | Производитель. |
| origin_family | `TEXT` |  | Семейство происхождения. |
| program_key | `TEXT` |  | Ключ программы. |
| producer_name | `TEXT` |  | Имя производителя. |
| producer_description | `TEXT` |  | Описание производителя. |
| producer_link_registered_at | `TEXT` |  | Момент привязки. |
| producer_identity_basis | `TEXT` |  | Основание привязки. |

### gig_provenance

**Вид:** таблица (SQLite) · **Источник:** `fiverr/producer_registry.py`

SQL-представление (VIEW): гиги с полным происхождением производителя.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| context_source_id | `INTEGER` |  | Источник контекста. |
| producer_source_id | `INTEGER` |  | Производитель. |
| origin_family | `TEXT` |  | Семейство происхождения. |
| program_key | `TEXT` |  | Ключ программы. |
| producer_name | `TEXT` |  | Имя производителя. |
| producer_description | `TEXT` |  | Описание производителя. |
| observed_at | `TEXT` |  | Момент наблюдения. |
| loaded_at | `TEXT` |  | Момент записи. |
| run_id | `TEXT` |  | Запуск. |
| producer_identity_basis | `TEXT` |  | Основание привязки. |

### record_producer_sources

**Вид:** таблица (SQLite) · **Источник:** `fiverr/producer_registry.py`

SQL-представление (VIEW): происхождение каждой записи с производителем.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| table_name | `TEXT` |  | Имя таблицы. |
| record_id | `TEXT` |  | ID записи. |
| producer_source_id | `INTEGER` |  | Производитель. |
| producer_name | `TEXT` |  | Имя производителя. |
| provenance_description | `TEXT` |  | Описание производителя. |
| origin_family | `TEXT` |  | Семейство происхождения. |
| program_key | `TEXT` |  | Ключ программы. |

### ContractKind

**Вид:** enum / классификатор · **Источник:** `fiverr/contracts.py`

Значения `kind` файловых контрактов/конвертов. RAW='fiverr.gig.raw'; PARSED='fiverr.gig.parsed'; также: 'fiverr.gig.saved', 'fiverr.gig.html', 'fiverr.media.result', 'fiverr.pipeline.result', 'fiverr.bulk_details.result', 'fiverr.search.result', 'fiverr.category.page', 'fiverr.categories.result', 'fiverr.media.request', 'fiverr.filtered-category-campaign'.


### ObservationKind

**Вид:** enum / классификатор · **Источник:** `fiverr/db/observations.py`

Типы наблюдений (`observations.kind` и record kinds): 'gig_detail', 'search_page', 'category_page', 'portfolio_project', 'gig_availability', 'gig_collection_failure', 'external_record', 'legacy_item_observation', 'legacy_browser_*', 'kaggle_row'. Record kinds (page.records): 'gig', 'portfolio_project', 'seller_portfolio'.


### MediaScope

**Вид:** enum / классификатор · **Источник:** `fiverr/parsing/detail.py`

Область медиа (`scope`): 'delivered_work', 'gig_gallery', 'seller_portfolio', 'seller_portfolio_preview', 'seller_portfolio_project', 'seller_portfolio_index', 'seller_intro_video', 'seller_avatar', 'listing_card', 'gig_preview', 'embedded_project_previews', 'unknown'.


### MediaKind

**Вид:** enum / классификатор · **Источник:** `fiverr/parsing/detail.py`

Тип медиа (`kind`): 'image', 'video', 'video_stream', 'project_preview', 'unknown'; для вложений портфолио — произвольный contentType (image/*, video/*, application/pdf и т.п.).


### CategoryRole

**Вид:** enum / классификатор · **Источник:** `fiverr/parsing/detail.py`

Роль категории (`role`): 'categoryId'→'category_id', 'subCategoryId'→'sub_category_id', 'nestedSubCategoryId'→'nested_sub_category_id'.


### TaskStatus

**Вид:** enum / классификатор · **Источник:** `fiverr/catalogue.py`

Статусы задач очереди (`tasks.status`): 'pending', 'running', 'done', 'failed', 'blocked'; внутренние состояния item-ов: 'started', 'success', 'failed', 'raw_saved', 'saved', 'unavailable'.


### RunStatus

**Вид:** enum / классификатор · **Источник:** `fiverr/catalogue.py`

Статусы снимка запуска/чекпойнта и сервиса: 'running', 'stopped', 'blocked', 'paused', 'partial', 'frontier_exhausted', 'retry_wait', 'waiting_owner', 'disk_wait', 'launch_error'.


### DownloadStatus

**Вид:** enum / классификатор · **Источник:** `fiverr/media.py`

Статусы события скачивания: 'downloaded', 'reused_in_run', 'reused_cached', 'failed'.


### SourceType

**Вид:** enum / классификатор · **Источник:** `fiverr/db/observations.py`

Типы источников (`sources.source_type`): 'parser', 'catalogue', 'search_query', 'gig_url', 'gig_url_list', 'external_dataset', 'file_import', 'manual'.


### ProducerKey

**Вид:** enum / классификатор · **Источник:** `fiverr/producer_registry.py`

Ключи производителей (реестр PARSERS): 'fiverr_search', 'fiverr_categories', 'fiverr_gig_details', 'fiverr_details', 'fiverr_pipeline', 'fiverr_bulk_details', 'fiverr_media', 'fiverr_catalogue'.


### ProviderName

**Вид:** enum / классификатор · **Источник:** `fiverr/providers.py`

Транспортные провайдеры: PROVIDERS=('hub',); legacy/конфигурационные значения 'scraperapi', 'decodo'.


### OriginFamily

**Вид:** enum / классификатор · **Источник:** `fiverr/producer_registry.py`

Семейство происхождения производителя: 'parsing', 'downloaded_dataset', 'manual_or_unknown'.


### ProducerRuleScope

**Вид:** enum / классификатор · **Источник:** `fiverr/producer_registry.py`

Область правила производителя: 'observation', 'run'.


### RunKind

**Вид:** enum / классификатор · **Источник:** `fiverr/producer_registry.py`

Типы запусков (`collection_runs.kind`): 'search', 'category', 'category_collection', 'details', 'pipeline', 'bulk_details', 'catalogue', 'import'.


### IdentityBasis

**Вид:** enum / классификатор · **Источник:** `fiverr/producer_registry.py`

Основания привязки производителя (`identity_basis`): 'explicit_program_registration', 'existing_source_registration', 'source_registered_before_data', 'registered_before_insert', 'historical_mapping_from_source_and_run_kind', 'historical_mapping_from_download_module'.


### CampaignFilter

**Вид:** enum / классификатор · **Источник:** `fiverr/campaign.py`

Фильтры кампании (FILTERS): ('seller_language','uk'), ('seller_language','ru'), ('seller_location','UA'), ('seller_location','RU'), ('seller_location','BY').


### CampaignSort

**Вид:** enum / классификатор · **Источник:** `fiverr/campaign.py`

Сортировки кампании (SORTS): 'rating', 'new'.


### Record

**Вид:** dataclass · **Источник:** `../model.py`

Общая запись результата разбора (одна сущность страницы).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `str` |  | Идентификатор записи (gig id или username:project_id). |
| kind | `str` |  | Тип записи (gig/portfolio_project/seller_portfolio). |
| title | `str` |  | Заголовок. |
| url | `str` |  | Канонический URL. |
| description | `str` |  | Текстовое описание (по умолчанию ''). |
| published_at | `str \| None` |  | Дата публикации (опционально). |
| data | `dict` |  | Нормализованная проекция/исходные данные. |

### Request

**Вид:** dataclass · **Источник:** `../model.py`

Запрос-фоллоуап, порождаемый разбором страницы.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| url | `str` |  | URL следующего запроса. |
| kind | `str` | DEFAULT 'listing' | Тип запроса (listing/detail). |

### Page

**Вид:** dataclass · **Источник:** `../model.py`

Результат разбора страницы: записи и следующие запросы.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| records | `list[Record]` |  | Записи страницы. |
| followups | `list[Request]` |  | Следующие запросы. |
| complete | `bool` | DEFAULT True | Признак полноты страницы. |

### ParseError

**Вид:** класс · **Источник:** `../model.py`

Исключение: ответ не удовлетворяет контракту данных площадки.


### BlockedError

**Вид:** класс · **Источник:** `../model.py`

Исключение: challenge/CAPTCHA/авторизационная стена требует вмешательства.


### PageError

**Вид:** класс · **Источник:** `fiverr/parsing/common.py`

Исключение: ответ Fiverr не прошёл объявленный контракт страницы (наследует ParseError).


### GigDetailModel

**Вид:** dataclass · **Источник:** `fiverr/parsing/detail.py`

Каноническая модель гига, возвращаемая _detail_model: id, title, seller_id, username, reviews, media, projection.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `str` |  | Нативный gigId (строкой). |
| title | `str` |  | Заголовок гига. |
| seller_id | `str \| None` |  | sellerId продавца. |
| username | `str \| None` |  | Имя пользователя продавца. |
| reviews | `list[ReviewProjection]` |  | Нормализованные отзывы. |
| media | `list[MediaProjection]` |  | Медиа-элементы (галерея + портфолио). |
| projection | `GigProjection` |  | Детальная проекция. |

### GigProjection

**Вид:** dataclass · **Источник:** `fiverr/parsing/detail.py`

Проекция гига (model['projection']): продавец, категории, пакеты, отзывы, медиа-ссылки, портфолио.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| seller | `SellerProjection` |  | Проекция продавца. |
| categories | `list[CategoryProjection]` |  | Категории с ролями. |
| packages | `object \| None` |  | Пакеты цен из payload. |
| reviews | `list[ReviewProjection]` |  | Нормализованные отзывы. |
| reviews_complete | `bool` |  | Полнота отзывов (False при частичном сборе). |
| media_references | `list[MediaReference]` |  | Все медиа-ссылки с областью. |
| original_media_complete | `bool` |  | Полнота исходных медиа. |
| source_format | `str` |  | 'perseus-initial-props'. |
| portfolio | `PortfolioSummary` |  | Сводка портфолио (если include_portfolio). |

### SellerProjection

**Вид:** dataclass · **Источник:** `fiverr/parsing/detail.py`

Проекция продавца в detail-модели.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `str \| None` |  | sellerId. |
| username | `str \| None` |  | Имя пользователя. |
| source | `dict` |  | Исходный объект seller. |

### CategoryProjection

**Вид:** dataclass · **Источник:** `fiverr/parsing/detail.py`

Категория гига в проекции.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `str` |  | Нативный ID категории. |
| name | `str \| None` |  | Название категории. |
| parent_id | `str \| None` |  | Родительский ID (иерархия). |
| role | `str` |  | Роль: categoryId/subCategoryId/nestedSubCategoryId. |

### ReviewProjection

**Вид:** dataclass · **Источник:** `fiverr/parsing/detail.py`

Нормализованный отзыв гига.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `str \| None` |  | Нативный ID отзыва. |
| author | `str \| None` |  | Имя автора (username). |
| rating | `float \| None` |  | Оценка 0..5. |
| comment | `str \| None` |  | Текст отзыва. |
| created_at | `str \| int \| float \| None` |  | Дата создания. |
| source | `dict` |  | Исходный объект отзыва. |

### MediaProjection

**Вид:** dataclass · **Источник:** `fiverr/parsing/detail.py`

Медиа-элемент гига (слайд галереи или превью портфолио).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| position | `int` |  | Позиция (1-based). |
| scope | `str` |  | Область: gig_gallery/delivered_work/seller_portfolio/… |
| kind | `str \| None` |  | Тип медиа. |
| source | `dict` |  | Исходный слайд/объект. |
| references | `list[MediaReference]` |  | Наблюдаемые URL-ссылки. |
| identity_path | `str \| None` |  | Путь идентичности (для портфолио). |

### MediaReference

**Вид:** dataclass · **Источник:** `fiverr/parsing/common.py`

Одна наблюдаемая медиа-ссылка (результат обхода _references).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| url | `str` |  | URL. |
| source_path | `str` |  | Путь к полю в исходном payload. |
| requires_resolution | `bool` |  | Содержит ли URL PLACEHOLDER. |
| scope | `str \| None` |  | Область (в проекциях). |
| downloaded | `bool \| None` |  | Признак скачанности (в проекциях). |

### PortfolioSummary

**Вид:** dataclass · **Источник:** `fiverr/portfolio.py`

Сводка портфолио продавца (portfolio_summary).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| projects_count | `int \| None` |  | Число проектов. |
| observed_projects | `int` |  | Наблюдаемых проектов. |
| reported_counts | `dict` |  | Счётчики из разных блоков. |
| count_conflict | `bool` |  | Конфликт счётчиков. |
| next_project_ids | `list[str]` |  | ID следующих (незагруженных) проектов. |
| projects_complete | `bool` |  | Полнота перечисления проектов. |
| complete | `bool` |  | Полнота + пусто. |
| scope | `str` |  | 'embedded_project_previews'. |

### CardEntry

**Вид:** dataclass · **Источник:** `fiverr/parsing/listing.py`

Минимальная карточка выдачи (_card_entry): обязательные поля исходной карточки.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| page | `int` |  | Номер страницы. |
| position_on_page | `int` |  | Позиция на странице. |
| gig_id | `str \| int` |  | ID гига. |
| details_url | `str` |  | Канонический URL деталей. |
| title | `str` |  | Заголовок. |
| seller_name | `str \| None` |  | Имя продавца. |
| field_profile | `str` |  | 'minimal-v1'. |
| source | `dict` |  | Исходная карточка. |
| source_path | `str` |  | Путь к карточке в payload. |

### CardFields

**Вид:** dataclass · **Источник:** `fiverr/parsing/listing.py`

Расширенные поля карточки (card_fields) для нормализованной записи.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| seller | `dict` |  | Поля продавца (seller_id, seller_name, seller_level, seller_country, seller_rating, seller_online, is_pro). |
| price | `object` |  | price_i. |
| packages | `object` |  | Пакеты. |
| gig_rating | `object` |  | buying_review_rating. |
| review_count | `object` |  | buying_review_rating_count. |
| position_on_page | `int` |  | Позиция. |
| media_references | `list[MediaReference]` |  | Медиа карточки. |
| categories | `dict` |  | category_id/sub_category_id/nested_sub_category_id. |

### ListingFields

**Вид:** dataclass · **Источник:** `fiverr/parsing/listing.py`

Полный набор полей карточки исследования (listing_fields): отображает исходные поля в именованные.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| placement_type | `object` |  | type. |
| category_id | `object` |  | category_id. |
| subcategory_id | `object` |  | sub_category_id. |
| seller_country | `object` |  | seller_country. |
| seller_level | `object` |  | seller_level. |
| seller_display_name | `object` |  | seller_display_name. |
| avatar_url | `object` |  | seller_img. |
| price | `object` |  | price_i. |
| currency | `object` |  | currency. |
| rating | `object` |  | buying_review_rating. |
| reviews | `object` |  | buying_review_rating_count. |
| seller_rating | `object` |  | seller_rating. |
| is_pro | `object` |  | is_pro. |
| is_featured | `object` |  | is_featured. |
| is_fiverr_choice | `object` |  | is_fiverr_choice. |
| seller_id | `object` |  | seller_id. |
| seller_online | `object` |  | seller_online. |
| seller_unavailable | `object` |  | is_seller_unavailable. |
| seller_languages | `object` |  | seller_languages. |
| gig_status | `object` |  | status. |
| nested_subcategory_id | `object` |  | nested_sub_category_id. |
| description | `object` |  | description. |
| offer_consultation | `object` |  | offer_consultation. |
| hourly_rate_raw | `object` |  | hourly_rate. |
| package_count | `object` |  | num_of_packages. |
| selected_package_id | `object` |  | package_i. |
| extra_fast | `object` |  | extra_fast. |
| packages | `object` |  | packages. |
| recurring_options | `object` |  | recurring_options. |
| has_recurring_option | `object` |  | has_recurring_option. |
| metadata | `object` |  | metadata. |
| choice_eligibilities | `object` |  | choice_eligibilities. |
| seller_url | `str \| None` |  | Канонический URL продавца. |
| recommended_package | `object` |  | Рекомендованный пакет. |
| media | `dict` |  | assets/attachments/filtered_delivery_attachments. |

### ListingModel

**Вид:** dataclass · **Источник:** `fiverr/parsing/listing.py`

Модель выдачи (_listing_model): записи, признак продолжения, сырьё и пагинация.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| entries | `list[CardEntry]` |  | Карточки выдачи. |
| has_more | `bool` |  | Признак продолжения. |
| attrs | `dict` |  | listingAttributes. |
| raw | `dict` |  | rawListingData. |
| listings | `list` |  | Список секций listings. |
| pagination | `dict` |  | Пагинация (total/page_size/page/offset). |

### RawGigEnvelope

**Вид:** контракт / interface · **Источник:** `fiverr/contracts.py`

Конверт RAW='fiverr.gig.raw' (сырой захват гига). schema_version=VERSION(1).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| schema_version | `int` | NOT NULL =VERSION(1) | Версия контракта. |
| kind | `str` | ='fiverr.gig.raw' | Тип конверта. |
| ok | `bool` | =True | Признак успеха. |
| acquisition_id | `str` | NOT NULL | Идентификатор получения. |
| url | `str` | NOT NULL | Канонический URL гига. |
| observed_at | `str` | NOT NULL | ISO-8601 момент наблюдения. |
| provider | `str` | NOT NULL | Провайдер (hub). |
| payload | `object \| None` |  | Извлечённый JSON гига. |
| transport | `dict` |  | HTTP-статус, заголовки, credits. |
| error | `str \| None` |  | Код ошибки при неудаче. |
| fetch_state | `str` |  | started/received/finished. |
| raw_file | `str \| None` |  | Путь к HTML при archive. |
| failure_stage | `str \| None` |  | Этап сбоя. |
| exception | `dict \| None` |  | Безопасные детали исключения. |

### ParsedGigEnvelope

**Вид:** контракт / interface · **Источник:** `fiverr/gig.py`

Конверт PARSED='fiverr.gig.parsed' (разобранный гиг в строки v6).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| schema_version | `int` | =VERSION(1) | Версия контракта. |
| kind | `str` | ='fiverr.gig.parsed' | Тип конверта. |
| ok | `bool` | =True | Признак успеха. |
| acquisition_id | `str` |  | Идентификатор получения. |
| url | `str` |  | URL гига. |
| observed_at | `str` |  | Момент наблюдения. |
| provider | `str` |  | Провайдер. |
| parser_version | `int` |  | Версия парсера (1/2/3). |
| raw | `RawGigEnvelope` |  | Вложенный сырой конверт. |
| tables | `dict[str,list[dict]]` |  | Строки всех таблиц v6 (ключи TABLE_COLUMNS). |

### SavedGigReceipt

**Вид:** контракт / interface · **Источник:** `fiverr/gig_writer.py`

Квитанция сохранения 'fiverr.gig.saved' — результат _save_gig.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| schema_version | `int` | =VERSION(1) | Версия. |
| kind | `str` | ='fiverr.gig.saved' | Тип. |
| ok | `bool` | =True | Признак успеха. |
| database | `str` |  | Абсолютный путь БД. |
| observation_id | `str` |  | ID наблюдения. |
| gig_row_id | `str` |  | identity(observation_id,'gig'). |
| source_id | `int` |  | ID источника. |
| run_id | `str \| None` |  | Запуск. |
| added | `bool` |  | Добавлена ли запись. |
| url | `str` |  | URL гига. |
| observed_at | `str` |  | Момент наблюдения. |
| acquisition_id | `str` |  | ID получения. |
| gig_id | `str` |  | Нативный gigId. |
| parsed_file | `str` |  | Путь к parsed-файлу. |

### SearchResultEnvelope

**Вид:** контракт / interface · **Источник:** `fiverr/search.py`

Результат поиска 'fiverr.search.result' (search_file).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| schema_version | `int` | =1 | Версия. |
| kind | `str` | ='fiverr.search.result' | Тип. |
| ok | `bool` |  | Признак успеха. |
| results | `list` |  | Строки карточек (minimal-v1). |
| status | `dict` |  | Статус поиска (complete/stop_reason/positions/…). |
| run_directory | `str` |  | Каталог запуска. |

### PipelineResultEnvelope

**Вид:** контракт / interface · **Источник:** `fiverr/pipeline.py`

Результат pipeline 'fiverr.pipeline.result' (schema_version=2).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| schema_version | `int` | =2 | Версия. |
| kind | `str` | ='fiverr.pipeline.result' | Тип. |
| ok | `bool` |  | Признак успеха. |
| complete | `bool` |  | Полнота. |
| selected_complete | `bool` |  | Полнота выбранных. |
| error | `str \| None` |  | Код ошибки. |
| query | `str` |  | Запрос. |
| database | `str` |  | БД. |
| collection_id | `str` |  | ID коллекции (run_id). |
| run_directory | `str` |  | Каталог запуска. |
| search_complete | `bool` |  | Полнота поиска. |
| search_end_reason | `str \| None` |  | Причина окончания поиска. |
| search_positions | `int` |  | Число позиций. |
| gig_limit | `int` |  | Лимит гигов. |
| saved_gigs | `int` |  | Сохранено гигов. |
| media_downloaded | `bool` |  | Скачаны ли медиа. |
| detail_cost | `dict` |  | Стоимость деталей. |
| updated_at | `str` |  | Момент обновления. |

### BulkDetailsResultEnvelope

**Вид:** контракт / interface · **Источник:** `fiverr/bulk_details.py`

Результат пакетного сбора 'fiverr.bulk_details.result' (schema_version=1).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| schema_version | `int` | =1 | Версия. |
| kind | `str` | ='fiverr.bulk_details.result' | Тип. |
| collection_id | `str` |  | ID коллекции. |
| card_collection_id | `str \| None` |  | ID коллекции карточек. |
| database | `str` |  | БД. |
| run_directory | `str` |  | Каталог. |
| items_total | `int` |  | Всего item-ов. |
| saved_gigs | `int` |  | Сохранено. |
| failed_gigs | `int` |  | Ошибок. |
| unavailable_gigs | `int` |  | Недоступных. |
| pending_gigs | `int` |  | Ожидающих. |
| deferred_gigs | `int` |  | Отложенных. |
| requests_reserved | `int` |  | Забронировано запросов. |
| max_requests | `int` |  | Лимит запросов. |
| workers | `int` |  | Используемые workers. |
| configured_workers | `int` |  | Настроенные workers. |
| execution | `dict` |  | Операционные настройки. |
| queue_capacity | `int` |  | Ёмкость очереди. |
| policy | `dict` |  | Политика сбоев. |
| health | `dict` |  | Снимок Health. |
| complete | `bool` |  | Полнота. |
| finished | `bool` |  | Завершено ли. |
| ok | `bool` |  | Признак успеха. |
| stop_reason | `str` |  | Причина остановки. |
| error | `str \| None` |  | Фатальная ошибка. |
| elapsed_seconds | `float` |  | Время выполнения. |
| updated_at | `str` |  | Момент обновления. |

### MediaResultEnvelope

**Вид:** контракт / interface · **Источник:** `fiverr/media.py`

Отчёт скачивания медиа 'fiverr.media.result'.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| schema_version | `int` | =VERSION(1) | Версия. |
| kind | `str` | ='fiverr.media.result' | Тип. |
| namespace | `str` |  | gig/portfolio. |
| ok | `bool` |  | Полнота. |
| requested_observations | `list` |  | Запрошенные наблюдения. |
| selected_links | `int` |  | Выбрано ссылок. |
| selected_unique_urls | `int` |  | Уникальных URL. |
| processed_unique_urls | `int` |  | Обработано URL. |
| quarantined_unique_urls | `int` |  | Карантинных URL. |
| file_limit_reached | `bool` |  | Достигнут лимит файлов. |
| received_bytes | `int` |  | Получено байт. |
| network_requests | `int` |  | Сетевых запросов. |
| reuse_existing | `bool` |  | Переиспользование. |
| complete | `bool` |  | Полнота. |
| stop_reason | `str \| None` |  | Причина остановки. |
| events | `list` |  | События скачивания. |

### CategoryPageResult

**Вид:** контракт / interface · **Источник:** `fiverr/parsing/listing.py`

Результат страницы категории 'fiverr.category.page' (parse_category, schema_version=1).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| schema_version | `int` | =1 | Версия. |
| kind | `str` | ='fiverr.category.page' | Тип. |
| field_profile | `str` | ='minimal-v1' | Профиль полей. |
| category_path | `str` |  | Путь категории. |
| page | `int` |  | Номер страницы. |
| has_more | `bool` |  | Признак продолжения. |
| next_offset | `int \| None` |  | Следующий offset. |
| num_found | `int \| None` |  | Заявленное число. |
| category_ids | `dict` |  | ID категорий. |
| breadcrumbs | `list` |  | Хлебные крошки. |
| gigs | `list` |  | Минимальные строки карточек. |

### CampaignPlan

**Вид:** контракт / interface · **Источник:** `fiverr/campaign.py`

План кампании 'fiverr.filtered-category-campaign' (schema_version=1).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| schema_version | `int` | =1 | Версия. |
| kind | `str` | ='fiverr.filtered-category-campaign' | Тип. |
| root | `str` |  | Корень (categories/video-animation). |
| categories | `list[str]` |  | Выбранные подкатегории (4 сегмента). |
| slices | `list[dict]` |  | Срезы: category_path/filter_name/filter_value/sort/url. |

### CampaignParser

**Вид:** класс · **Источник:** `fiverr/rankings.py`

Адаптер-парсер кампании: проверяет ответы до их коммита в очередь.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| NAME | `str` |  | parser.NAME = 'fiverr'. |
| DOMAINS | `tuple` |  | parser.DOMAINS. |
| rows | `dict` |  | Срезы плана по ключу (category_path, filter, sort). |

