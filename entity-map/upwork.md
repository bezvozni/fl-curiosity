# Карта сущностей — Upwork

Полная схема: все сущности, поля с типами и ограничениями, связи с кардинальностью. Рендерится в Mermaid на GitHub/GitLab/VS Code.

## Диаграмма связей

```mermaid
erDiagram
    Record ||--|| records : "asdict(record)+capture_kind → records.data_json"
    Record ||--o{ observations : "task_id + (platform,kind,record_id)"
    Record }o--|| Page : "Page.records"
    Request ||--|| tasks : "tasks.run_id + url + kind"
    Request }o--|| Page : "Page.followups"
    Page ||--o{ Record : "Page.records"
    Page ||--o{ Request : "Page.followups"
    runs ||--o{ tasks : "tasks.run_id → runs.id"
    tasks }o--|| runs : "run_id"
    tasks ||--|| responses : "responses.task_id → tasks.id"
    tasks ||--o{ observations : "observations.task_id → tasks.id"
    responses }o--|| tasks : "task_id"
    records ||--|| job : "platform='upwork' AND kind='job' AND record_id=id"
    records ||--o{ observations : "(platform,kind,record_id)"
    observations }o--|| tasks : "task_id"
    observations }o--|| records : "(platform,kind,record_id)"
    observations ||--|| job : "record_id"
    upwork_run ||--o{ upwork_observation : "upwork_observation.run_id → upwork_run.id"
    upwork_job ||--o{ upwork_observation : "upwork_observation.uid → upwork_job.uid"
    upwork_job ||--|| job : "uid ↔ record_id '~<цифры>'"
    upwork_observation }o--|| upwork_run : "run_id"
    upwork_observation }o--|| upwork_job : "uid"
    job ||--|| records : "platform='upwork',kind='job',record_id=id"
    job ||--o{ observations : "record_id"
    job ||--|| normalized_job_detail : "data.normalized"
    job ||--|| normalized_job_card : "data.normalized"
    job ||--|| contract_terms : "data.current_terms"
    job ||--|| server_detail : "data.server_detail"
    job ||--|| search_page : "data.search_page"
    job ||--|| upwork_job : "record_id ↔ upwork_job.uid"
    normalized_job_detail ||--|| job : "job.data.normalized"
    normalized_job_detail ||--|| contract_terms : "current_terms"
    normalized_job_detail ||--|| client_profile : "client"
    normalized_job_detail ||--|| job_activity : "activity"
    normalized_job_card ||--|| job : "job.data.normalized"
    normalized_job_card ||--|| contract_terms : "current_terms"
    contract_terms ||--|| job : "job.data.current_terms"
    client_profile ||--|| normalized_job_detail : "client"
    job_activity ||--|| normalized_job_detail : "activity"
    server_detail ||--|| job : "job.data.server_detail"
    search_page ||--|| paging : "paging"
    search_page ||--o{ taxonomy_category : "categories"
    search_page ||--|| job : "job.data.search_page"
    taxonomy_category }o--|| search_page : "categories"
    server_context ||--|| job : "job.data.server_context"
    structured_job ||--|| job : "job.data.structured"
    dom_search_card ||--|| job : "job_uid/job_id"
    dom_search_snapshot ||--o{ dom_search_card : "cards"
    dom_search_snapshot ||--|| search_pagination : "pagination"
    dom_detail_snapshot ||--|| job : "job_id"
    dom_detail_snapshot ||--|| capture_completeness : "capture_completeness"
    collect_state ||--o{ collect_item : "items"
    collect_item }o--|| collect_state : "items"
    crawl_state ||--o{ crawl_route : "routes"
    crawl_state ||--o{ crawl_item : "items"
    crawl_state ||--|| collection_scope : "scope"
    crawl_route ||--o{ route_page : "pages"
    route_page }o--|| crawl_route : "pages"
    crawl_item ||--o{ discovery : "discoveries"
    crawl_item ||--|| job : "job_id"
    watch_state ||--o{ partition : "partitions"
    partition }o--|| watch_state : "partitions"
    parse_web_snapshot ||--|| job : "job_id"
    Record {
        str id "Стабильный идентификатор площадки (для Upwork — '~<цифры>', canonical identity)."
        str kind "Вид сущности; для Upwork всегда 'job'."
        str title "Заголовок вакансии."
        str url "Канонический URL (https://www.upwork.com/jobs/~ID)."
        str description "Краткое описание/сниппет вакансии."
        str | None published_at "ISO-8601 дата публикации (из JSON-LD datePosted или server publishTime)."
        dict data "Словарь произвольных полей площадки; сериализуется в data_json (см. сущность job)."
    }
    Request {
        str url "URL запроса."
        str kind "Вид задачи: 'listing' или 'detail'."
    }
    Page {
        list[Record] records "Извлечённые записи (карточки/детали вакансий)."
        list[Request] followups "Следующие запросы (пагинация listing, раскрытие detail)."
        bool complete "Признак полноты страницы; False блокирует сохранение в Store.finish."
    }
    runs {
        TEXT id "UUID запуска (uuid4().hex)."
        TEXT platform "'upwork'."
        TEXT source "Стартовый URL запуска."
        REAL started_at "Unix-time начала."
        REAL updated_at "Unix-time последнего изменения."
        TEXT status "Статус запуска (running/complete/pending/blocked/failed)."
        TEXT mode "Режим: live или replay."
        TEXT scope "Область запуска (full/detail/global_head/global_catchup:<id>/global_backfill)."
    }
    tasks {
        INTEGER id "Автоинкремент."
        TEXT run_id FK "Принадлежность запуску."
        TEXT url "URL запроса."
        TEXT kind "'listing' или 'detail'."
        TEXT status "pending/running/done/blocked/failed."
        INTEGER attempts "Число попыток."
        REAL ready_at "Время готовности к выполнению (backoff)."
        TEXT owner "Владелец активной lease (worker id)."
        REAL lease_until "Срок аренды задачи."
        TEXT error "Последняя ошибка (код, напр. 'HTTP 429')."
    }
    responses {
        INTEGER task_id FK "Задача-источник."
        REAL fetched_at "Время получения."
        INTEGER status_code "HTTP-код."
        TEXT sha256 "Хэш тела (проверка целостности при повторном разборе)."
        BLOB body "Сырые байты ответа."
    }
    records {
        TEXT platform "'upwork'."
        TEXT kind "'job'."
        TEXT record_id "Стабильный id вакансии '~<цифры>'."
        TEXT title "Заголовок."
        TEXT url "Канонический URL."
        TEXT description "Описание/сниппет."
        TEXT published_at "ISO-8601 дата публикации (или NULL)."
        REAL first_seen_at "Unix-time первого наблюдения."
        REAL last_seen_at "Unix-time последнего наблюдения."
        TEXT data_json "JSON-снимок Record + capture_kind (поля job.data, см. сущность job)."
    }
    observations {
        INTEGER task_id FK "Задача, породившая наблюдение."
        TEXT platform "'upwork'."
        TEXT kind "'job'."
        TEXT record_id "'~<цифры>'."
        TEXT data_json "Снимок Record + capture_kind."
    }
    collector_schema {
        INTEGER version "Номер версии схемы."
    }
    upwork_run {
        INTEGER id "Идентификатор импорта."
        TEXT started_at "ISO-8601 UTC начала импорта."
        TEXT finished_at "ISO-8601 UTC завершения."
        TEXT cluster "Метка кластера; здесь 'offline-api'."
        TEXT request_json "JSON источника (file, sha256, method='saved_apify_api_response')."
        INTEGER returned_items "Число элементов в ответе."
        INTEGER unique_items "Число уникальных uid."
        TEXT status "'running'/'complete'."
        TEXT error "Ошибка импорта."
    }
    upwork_job {
        TEXT uid "Стабильный id ('~<цифры>'; из uid/id/jobId)."
        TEXT title "Заголовок."
        TEXT description "Описание."
        TEXT created_at "Дата создания (createdAt/date_posted/postedOn)."
        TEXT published_at "Дата публикации (publishedAt/date_posted/postedOn); добавляется ALTER при отсутствии."
        TEXT url "URL (externalLink/url)."
        TEXT category "Категория (category/category_name)."
        TEXT skills_json "JSON-список навыков."
        REAL fixed_budget "Фиксированный бюджет (budget.fixedBudget/price)."
        REAL hourly_min "Мин. часовая ставка (budget.hourlyRate.min/price_min)."
        REAL hourly_max "Макс. часовая ставка (budget.hourlyRate.max/price_max)."
        INTEGER application_cost "Стоимость подачи (applicationCost)."
        TEXT experience_level "Уровень опыта (vendor.experienceLevel/experience_level)."
        TEXT english_level "Уровень английского (vendor.englishLevel/qual_pref_english)."
        TEXT client_country "Страна клиента (client.countryCode/client_location)."
        INTEGER client_payment_verified "Проверка оплаты клиента (0/1/NULL)."
        REAL client_total_spent "Всего потрачено клиентом (stats.totalSpent/total_spent)."
        INTEGER client_total_hires "Всего наймов (stats.totalHires/hires)."
        REAL client_hire_rate "Процент найма (stats.hireRate/hire_rate)."
        REAL client_avg_rate "Средняя ставка клиента (stats.avgRate/avg_hourly_rate)."
        TEXT raw_json "Полный сырой JSON элемента."
        TEXT first_seen "ISO-8601 первого наблюдения."
        TEXT last_seen "ISO-8601 последнего наблюдения."
    }
    upwork_observation {
        INTEGER id "Идентификатор наблюдения."
        INTEGER run_id FK "Импорт-источник."
        TEXT uid "id вакансии '~<цифры>'."
        TEXT observed_at "ISO-8601 UTC наблюдения."
        TEXT raw_json "Сырой JSON элемента."
    }
    job {
        str id "record_id '~<цифры>' (canonical identity)."
        str kind "Всегда 'job'."
        str title "Заголовок вакансии."
        str url "Канонический URL https://www.upwork.com/jobs/~ID."
        str description "Описание/сниппет."
        str | None published_at "ISO-8601 публикации (JSON-LD datePosted / server publishTime)."
        str data.capture_kind "'listing' или 'detail' — из kind задачи; управляет приоритетом при конфликте records."
        str data.source_format "Формат источника (см. enum source_format)."
        dict data.source "Сырой нативный источник (JSON-LD, Nuxt-объект, карточка HTML, сохранённый DOM-снимок)."
        dict data.normalized "Нормализованные поля (normalized_job_detail или normalized_job_card)."
        dict data.current_terms "Условия контракта (contract_terms)."
        str data.scope "'project_detail' / 'listing_card' / 'public_category_sample'."
        bool data.detail_complete "Деталь получена полностью."
        bool data.client_history_expanded "История клиента раскрыта."
        bool data.attachments_downloaded "Вложения скачаны."
        str | None data.main_text "Полный текст <main> (деталь)."
        dict | None data.server_detail "Проекция __NUXT__ vuex.jobDetails (server_detail)."
        dict | None data.server_source "Нативный объект job из Nuxt/server search."
        list | None data.server_appearances "Позиции появления в выдаче (position_on_page, source_path, source)."
        dict | None data.server_context "Контекст категории Nuxt (server_context)."
        dict | None data.structured "Нативные структурные поля Nuxt (structured_job)."
        int | None data.reported_total "Заявленное число вакансий в категории/поиске."
        str | None data.category_url "URL категории."
        dict | None data.search_page "Метаданные поисковой страницы (search_page)."
        str | None data.visible_description "Видимое описание при расхождении с серверным."
    }
    normalized_job_detail {
        str job_id "'~<цифры>'."
        str | None job_uid "Нативный job_uid из карточки/снимка."
        str title "Заголовок."
        str url "URL без query."
        str description "Текст описания (до блока контракта)."
        dict current_terms "contract_terms."
        dict client "client_profile."
        list description_unit_prices "Список price_mention."
        list[str] description_money_evidence "Контексты денежных сумм в описании."
        str | None posted_relative_raw "Сырой относительный срок 'Posted ...'."
        None published_at "Всегда None в DOM-нормализации; дата берётся из server/JSON-LD."
        dict activity "job_activity."
        str | None skills_raw "Сырой блок 'Skills and Expertise'."
        str | None preferred_qualifications_raw "Сырой блок 'Preferred qualifications'."
        str | None screening_questions_raw "Сырые скрининговые вопросы."
        dict contract_attributes "contract_attributes."
        dict client_attributes "client_attributes."
        list page_links "Ссылки страницы [{text, href}]."
        dict capture_completeness "capture_completeness."
        str | None client_history_raw "Сырой блок истории клиента."
        bool history_complete "История получена полностью (False)."
        None job_payment_amount "Подтверждённая сумма оплаты (None)."
        dict evidence "Сырые блоки {contract, client_profile, activity}."
        str parser_version "Версия парсера (FIELD_VERSION)."
    }
    normalized_job_card {
        str job_id "'~<цифры>'."
        str | None job_uid "Нативный job_uid."
        str title "Заголовок."
        str url "URL."
        str | None description "Сниппет описания."
        dict current_terms "contract_terms."
        dict client "client_profile."
        str | None posted_relative_raw "'Posted ...'."
        None published_at "Всегда None."
        str | None position "Позиция карточки на странице (data-ev-position)."
        str | None page "Номер страницы (data-ev-page_number)."
        str parser_version "Версия парсера."
    }
    contract_terms {
        str | None model "'fixed' / 'hourly' / None (см. enum contract_model)."
        float | None budget "Фиксированный бюджет (Est. budget / Fixed-price)."
        float | None hourly_min "Нижняя граница часовой ставки."
        float | None hourly_max "Верхняя граница часовой ставки."
        None currency "Всегда None (валюта не подтверждена)."
        str | None symbol "'$' при наличии суммы; в _terms переименован в display_symbol."
        str | None display_symbol "Символ валюты в варианте _terms."
    }
    client_profile {
        dict | None total_spent "money_display (всего потрачено)."
        float | None rating "Рейтинг клиента."
        bool | None payment_verified "True/False/None по маркерам 'Payment verified'/'not verified'."
        int | None total_hires "Число наймов."
        float | None historical_hourly_average "Историческая средняя ставка ($/hr)."
    }
    money_display {
        str raw "Исходная строка суммы."
        float value "Числовое значение с учётом суффикса K/M/B."
        bool approximate "Приблизительно (суффикс или '+')."
        bool lower_bound "Нижняя граница (символ '+')."
        None currency "Всегда None."
        str symbol "'$'."
    }
    price_mention {
        float amount_min "Минимальная сумма."
        float amount_max "Максимальная сумма (или = amount_min)."
        str unit_raw "Единица (video/project/package/month/hour/…)."
        str qualifier "'up_to' / 'starting_from' / 'range' / 'quoted_amount'."
        str display_symbol "'$'."
        str | None currency "'USD' при явном указании, иначе None."
        str evidence "Совпавшая подстрока."
        str context "Окружающий контекст (±50/100 символов)."
    }
    job_activity {
        int | None job_hires "Наймы по заказу."
        int | None interviewing "Число интервьюируемых."
        str | None proposals "Сырая строка 'Proposals: ...'."
        int | None invites_sent "Отправлено приглашений."
        int | None unanswered_invites "Без ответа."
        str | None last_viewed_raw "'Last viewed by client: ...'."
    }
    contract_attributes {
        str | None experience_level "'Entry Level' / 'Intermediate' / 'Expert'."
        str | None duration_raw "Сырая длительность."
        str | None project_type "Тип проекта (Project Type)."
    }
    client_attributes {
        int | None jobs_posted "Опубликовано заказов."
        int | None hire_rate_percent "Процент найма."
        int | None active_hires "Активные наймы."
        str | None member_since_raw "'Member since ...'."
        bool | None phone_verified "True при 'Phone number verified'."
    }
    server_detail {
        dict job "Нативный объект job (ciphertext, title, postedOn/publishTime/createdOn и пр.)."
        dict | None buyer "Покупатель."
        dict | None openJobs "Открытые заказы."
        dict | None similarJobs "Похожие заказы."
        dict | None workHistory "История работы."
        dict | None applicants "Заявки."
        dict | None sands "Поля sands."
        dict | None enterpriseJobAdditionalInfo "Доп. сведения enterprise-заказа."
        dict | None teamUid "Команда."
        dict | None isPhoneVerified "Верификация телефона."
        dict | None clientSignals "Сигналы клиента."
        dict availability "availability (признаки неполноты)."
    }
    availability {
        bool history_complete "История получена полностью (False)."
        bool applicant_identities_complete "Идентичности заявок полны (False)."
        bool attachments_downloaded "Вложения скачаны (False)."
        list[str] unresolved "Нерешённые пункты (напр. 'server_snapshot_only')."
    }
    search_page {
        dict paging "paging (total/offset/count)."
        int per_page "Число элементов на странице (jobsPerPage)."
        list categories "Список taxonomy_category (category2_uid/subcategory2_uid)."
        dict split_options "Разбиения фильтров {t: [...], contractor_tier: [...]}."
    }
    paging {
        int total "Всего результатов."
        int offset "Смещение = (page-1)*per_page."
        int count "Число элементов на текущей странице."
    }
    taxonomy_category {
        str value "id категории (цифры)."
        str | None label "Название категории."
        list children "Подкатегории [{value, label}] (subcategory2_uid)."
    }
    server_context {
        dict search_params "Параметры поиска категории."
        dict skill_route "Маршрут навыка (params.skill = slug)."
        int total_jobs "Всего вакансий в категории."
        int | None total_jobs_without_current "Всего без текущей."
    }
    structured_job {
        any | None type "Тип (Hourly/Fixed)."
        any | None amount "Сумма."
        any | None maxAmount "Максимальная сумма."
        any | None createdOn "Дата создания."
        any | None renewedOn "Дата обновления."
        any | None ago "Относительный срок."
        any | None ontologySkills "Навыки онтологии."
        any | None engagement "Вовлечённость."
        any | None durationLabel "Метка длительности."
        any | None contractorTier "Уровень исполнителя."
    }
    capture_completeness {
        boolean expansion_finished "Раскрытие завершено."
        string[] unresolved "Нераскрытые пункты (напр. 'history_control_remains', 'expansion_not_finished')."
        string[] unavailable "Недоступные части (напр. 'bid_range_requires_membership')."
        number | undefined expansions "Число выполненных раскрытий."
        string | undefined history_scope "Область истории."
        boolean jobs_in_progress_checked "Проверена секция 'Jobs in progress'."
    }
    dom_search_card {
        string job_uid "data-ev-job-uid."
        string title "Текст h2 a."
        string url "href ссылки."
        string position "data-ev-position."
        string page "data-ev-page_number."
        string raw_text "innerText карточки."
        string | null description "innerText [data-test~=JobDescription]."
    }
    dom_search_snapshot {
        number schema_version "3."
        string kind "'search'."
        string route_id "id маршрута scope."
        number page "Номер страницы."
        string method "'hub_anonymous_playwright_dom'."
        string observed_at "ISO-8601 наблюдения."
        string url "Фактический URL."
        dom_search_card[] cards "Карточки."
        search_pagination pagination "Пейджинг."
        string aria_snapshot "ARIA-снимок main."
    }
    dom_detail_snapshot {
        number schema_version "2 (collect) / 3 (crawl)."
        number capture_version "2 в crawl (расширенное раскрытие)."
        string kind "'detail'."
        string method "'hub_anonymous_playwright_dom'."
        string job_id "'~<цифры>'."
        string job_uid "Нативный uid."
        string title "Заголовок."
        string card_title "Заголовок из карточки (crawl)."
        string requested_url "Запрошенный URL."
        string url "Фактический URL."
        string observed_at "ISO-8601 наблюдения."
        string main_text "innerText <main>."
        string aria_snapshot "ARIA-снимок main."
        object[] links "Ссылки [{text, href}]."
        capture_completeness capture_completeness "Полнота захвата."
    }
    search_pagination {
        boolean | null has_next "Есть следующая страница (null при неоднозначности)."
        number next_control_count "Число контролов 'Next page'."
        number | null current_page "Текущая страница из 'Current page N of M'."
        number | null total_pages "Всего страниц."
    }
    collect_state {
        number schema_version "2."
        string started_at "ISO-8601 старта."
        string query "Поисковый запрос (по умолч. 'video editing')."
        string sort "'recency'."
        number limit "Лимит элементов (1..10)."
        number min_navigation_interval_ms "Мин. интервал навигации."
        number max_attempts "Максимум попыток на элемент."
        collect_item[] items "Элементы."
        boolean discovery_complete "Поиск завершён."
        object | null blocked "Блокировка {reason, job_id?}."
        number last_navigation_ms "Время последней навигации."
        number discovery_attempts "Попытки discovery."
        string search_url "URL поиска."
        string search_raw_file "Путь сырого снимка поиска."
        number discovered "Число найденных карточек."
        number skipped_known "Пропущено известных id."
    }
    collect_item {
        string job_uid "Нативный uid."
        string title "Заголовок."
        string url "URL."
        string position "Позиция."
        string page "Страница."
        string raw_text "Сырой текст."
        string | null description "Описание."
        string job_id "'~<цифры>'."
        string card_observed_at "Время карточки."
        string status "item_status (pending/in_progress/captured/exhausted)."
        number attempts "Попытки."
        string raw_file "Путь сырого файла."
        string observed_at "Время наблюдения."
        object | null last_error "{at, message}."
    }
    crawl_state {
        number schema_version "3."
        string started_at "ISO-8601 старта."
        collection_scope scope "Область сбора."
        crawl_route[] routes "Маршруты поиска."
        crawl_item[] items "Элементы."
        object | null blocked "Блокировка."
        string run_status "'running'/'stopped'/'blocked'."
        string phase "collect_phase."
        number pid "PID процесса."
    }
    crawl_route {
        string id "id маршрута (entry/expert/...)."
        string label "Название."
        object params "Параметры поиска (subcategory2_uid, sort, contractor_tier, t, client_hires)."
        number next_page "Следующая страница."
        route_page[] pages "Собранные страницы."
        string status "route_status (pending/search_exhausted/page_cap_reached/pagination_unknown)."
        object attempts "Попытки по страницам {page: n}."
        string | undefined ended_at "Время завершения."
        boolean allow_page_cap "Разрешить достижение page cap."
    }
    route_page {
        number page "Номер страницы."
        string observed_at "Время наблюдения."
        string raw_file "Путь сырого файла."
        string[] ids "Список job_id страницы."
        object pagination "Сырой pagination снимка."
    }
    crawl_item {
        string job_id "'~<цифры>'."
        string job_uid "Нативный uid."
        string title "Заголовок."
        string url "URL."
        string position "Позиция."
        string page "Страница."
        string raw_text "Сырой текст."
        string | null description "Описание."
        string status "item_status (pending/captured/partial/unavailable/exhausted)."
        number attempts "Попытки."
        discovery[] discoveries "История обнаружений."
        string raw_file "Путь сырого файла детали."
        string observed_at "Время наблюдения."
        number | undefined capture_version "Версия захвата."
        string | undefined enrichment_reason "Причина повторного раскрытия."
        object | null last_error "Последняя ошибка."
    }
    discovery {
        string route_id "Маршрут."
        number page "Страница."
        string observed_at "Время."
        string raw_file "Файл."
        string position "Позиция карточки."
    }
    coverage {
        string scope "approved_scope."
        string updated_at "Время обновления."
        string run_status "Статус запуска."
        string | null phase "Фаза."
        number unique_ids "Уникальных id."
        object statuses "Счётчики по статусам."
        object[] routes "Сводка маршрутов."
        boolean reachable_search_exhausted "Все маршруты исчерпаны."
        boolean all_discovered_details_captured "Все детали захвачены."
        boolean full_upwork_database_export "Всегда false (нет гарантии полного экспорта)."
        object | null blocked "Блокировка."
        string caveat "Оговорка покрытия."
    }
    collection_scope {
        number schema_version "1."
        string approved_scope "Утверждённая область (Video & Animation целиком)."
        object[] routes "Маршруты [{id,label,params,allow_page_cap?}]."
        number min_action_interval_ms "Мин. интервал действий (15000)."
        number max_attempts "Максимум попыток (2)."
        string[] scope_of_information "Что собирается (карточки, описание, навыки, квалификации, скрининг, активность, профиль клиента, история, ссылки, DOM/ARIA)."
        string[] excluded_actions "Запрещённые действия (заявки, сообщения, платежи, внешние ссылки, скачивание вложений)."
        string coverage_caveat "Оговорка о неполноте экспорта."
        boolean discovery_first "Сначала discovery."
        number reference_count "Опорное число вакансий (13545)."
        string reference_count_evidence "Путь доказательства счётчика."
        string partition_evidence "Путь доказательства разбиения."
        string partition_warning "Предупреждение о разбиении."
    }
    watch_state {
        int version "1."
        str source "SOURCE (канонический head-URL)."
        str | None head_run "id активного head-запуска."
        float head_due "Время следующего head-опроса."
        float poll_interval "Текущий интервал опроса."
        list[str] last_head_ids "id прошлой head-страницы."
        dict | None sweep "Текущий catchup-sweep {run, boundary, overlap}."
        list deferred_sweeps "Отложенные sweep'ы."
        dict partitions "Карта partition (source → partition)."
        float | None last_head_at "Время последнего head."
        int head_cycles "Число head-циклов."
        int details_saved "Сохранено деталей."
        int pagination_revision "Ревизия пагинации (1)."
        float | None head_arrival_rate_per_second "Скорость появления вакансий."
        int | None new_jobs_last_head "Новых за head-цикл."
        int | None publication_lag_samples "Число замеров лага."
        float | None max_publication_to_detection_seconds "Макс. лаг публикация→детект."
        list | None quarantined_detail_tasks "Закреплённые detail-задачи."
        list | None quarantined_backfill_tasks "Закреплённые backfill-задачи."
    }
    partition {
        str run "id run партиции (scope 'global_backfill')."
        str status "'pending' / 'exhausted' / 'partitioned' / 'unresolved'."
        int pages "Число страниц."
        int | None reported_total "Заявленный total."
        bool capped "Достигнут ли cap (total > offset+count)."
    }
    parse_web_snapshot {
        str job_id "Стабильный id из URL (~ или %7E)."
        str url "URL без query."
        str title "Заголовок из '# ...'."
        str description "Текст описания (до блока карточки)."
        str | None contract_model "'fixed' / 'hourly' / None (contract_model)."
        float | None card_budget "Фиксированный бюджет карточки."
        float | None hourly_min "Мин. часовая ставка."
        float | None hourly_max "Макс. часовая ставка."
        None card_currency "Всегда None (валюта не подтверждена)."
        str | None card_display_symbol "'$' при наличии суммы в карточке."
        list description_unit_prices "Цены за единицу из описания (price_mentions)."
        list description_money_evidence "Контексты денежных сумм."
        str | None posted_relative_raw "'Posted ...'."
        str | None date_in_source_title "ISO-дата из заголовка источника (posted <Месяц ДД, ГГГГ>)."
        None published_at "Всегда None."
        str | None proposals_raw "'Proposals: ...'."
        int | None job_hires "Наймы по заказу."
        int | None interviewing "Интервьюируемые."
        int | None invites_sent "Приглашения."
        int | None client_total_hires "Наймы клиента."
        str | None client_total_spent_raw "'$X total spent'."
        bool job_payment_confirmed "Всегда False (оплата не подтверждена)."
        None job_payment_amount "Сумма подтверждённой оплаты (None)."
        list[str] skills "Список навыков."
        str card_evidence "Сырой блок карточки."
        str activity_evidence "Сырой блок активности."
        dict requirement_evidence_hints "Хинты требований по правилам (input_materials, deliverables_scope, deadline, revisions, tools_costs)."
        str semantic_review "'pending; keyword excerpts are not interpreted requirements'."
        list[str] warnings "Предупреждения (снимок не равен дате публикации и т.п.)."
        None possibly_open "Всегда None."
        bool independent_buyer_confirmed "Всегда False."
        str source_file "Путь исходного файла."
        str | None retrieved_at_utc "Время извлечения."
        str | None retrieval_method "Метод извлечения."
        str raw_sha256 "SHA-256 сырого текста."
        str parser_version "'1.1'."
        int observation_count "Число наблюдений (deduplicate)."
        list[str] possible_repost_ids "Возможные репосты по схожести описания (deduplicate)."
    }
    record_kind
    task_kind
    task_status
    run_mode
    run_scope
    collect_phase
    watch_role
    contract_model
    object_type
    route_status
    item_status
    source_format
    capture_method
    http_reason
    parse_reason
    route_rank
```

---

## Справочник сущностей и полей

### Record

**Вид:** dataclass · **Источник:** `model.py`

Общий контракт записи-наблюдения площадки (общая модель ядра). Upwork использует Record как единицу сохраняемой сущности job; метод Store.finish сериализует его через asdict() + capture_kind в data_json таблиц records/observations.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `str` |  | Стабильный идентификатор площадки (для Upwork — '~<цифры>', canonical identity). |
| kind | `str` |  | Вид сущности; для Upwork всегда 'job'. |
| title | `str` |  | Заголовок вакансии. |
| url | `str` |  | Канонический URL (https://www.upwork.com/jobs/~ID). |
| description | `str` | DEFAULT '' | Краткое описание/сниппет вакансии. |
| published_at | `str \| None` | DEFAULT None | ISO-8601 дата публикации (из JSON-LD datePosted или server publishTime). |
| data | `dict` | DEFAULT {} | Словарь произвольных полей площадки; сериализуется в data_json (см. сущность job). |

### Request

**Вид:** dataclass · **Источник:** `model.py`

Контракт followup-запроса (общая модель ядра). Upwork порождает followups типа listing (следующая страница) и detail (раскрытие карточки).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| url | `str` |  | URL запроса. |
| kind | `str` | DEFAULT 'listing' | Вид задачи: 'listing' или 'detail'. |

### Page

**Вид:** dataclass · **Источник:** `model.py`

Результат разбора одного HTTP-ответа: записи и followup-запросы (общая модель ядра). Канонический интерфейс parse(body,url,kind)->Page.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| records | `list[Record]` |  | Извлечённые записи (карточки/детали вакансий). |
| followups | `list[Request]` |  | Следующие запросы (пагинация listing, раскрытие detail). |
| complete | `bool` | DEFAULT True | Признак полноты страницы; False блокирует сохранение в Store.finish. |

### runs

**Вид:** таблица (SQLite) · **Источник:** `store.py`

Общая таблица ядра: один запуск сбора (platform/source/scope/mode). Upwork создаёт run через Store.start для scope 'full', 'detail', 'global_head', 'global_catchup:<id>', 'global_backfill'.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `TEXT` | PK | UUID запуска (uuid4().hex). |
| platform | `TEXT` | NOT NULL | 'upwork'. |
| source | `TEXT` | NOT NULL | Стартовый URL запуска. |
| started_at | `REAL` | NOT NULL | Unix-time начала. |
| updated_at | `REAL` | NOT NULL | Unix-time последнего изменения. |
| status | `TEXT` | NOT NULL | Статус запуска (running/complete/pending/blocked/failed). |
| mode | `TEXT` | NOT NULL, CHECK(mode IN ('live','replay')) | Режим: live или replay. |
| scope | `TEXT` | NOT NULL | Область запуска (full/detail/global_head/global_catchup:<id>/global_backfill). |

### tasks

**Вид:** таблица (SQLite) · **Источник:** `store.py`

Общая таблица ядра: очередь задач (URL+kind) с механизмом claim/lease. Upwork использует kind='listing' (поиск/категория) и kind='detail' (раскрытие вакансии).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `INTEGER` | PK | Автоинкремент. |
| run_id | `TEXT` | NOT NULL, FK→runs.id | Принадлежность запуску. |
| url | `TEXT` | NOT NULL | URL запроса. |
| kind | `TEXT` | NOT NULL | 'listing' или 'detail'. |
| status | `TEXT` | NOT NULL, DEFAULT 'pending' | pending/running/done/blocked/failed. |
| attempts | `INTEGER` | NOT NULL, DEFAULT 0 | Число попыток. |
| ready_at | `REAL` | NOT NULL, DEFAULT 0 | Время готовности к выполнению (backoff). |
| owner | `TEXT` |  | Владелец активной lease (worker id). |
| lease_until | `REAL` |  | Срок аренды задачи. |
| error | `TEXT` |  | Последняя ошибка (код, напр. 'HTTP 429'). |

### responses

**Вид:** таблица (SQLite) · **Источник:** `store.py`

Общая таблица ядра: неизменяемое тело HTTP-ответа для задачи. Для Upwork хранит сырой HTML/JSON страницы, по которому можно повторить разбор без сети.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| task_id | `INTEGER` | PK, FK→tasks.id | Задача-источник. |
| fetched_at | `REAL` | NOT NULL | Время получения. |
| status_code | `INTEGER` | NOT NULL | HTTP-код. |
| sha256 | `TEXT` | NOT NULL | Хэш тела (проверка целостности при повторном разборе). |
| body | `BLOB` | NOT NULL | Сырые байты ответа. |

### records

**Вид:** таблица (SQLite) · **Источник:** `store.py`

Общая таблица ядра: дедуплицированные сущности. Upwork пишет сюда строки platform='upwork', kind='job', record_id='~<цифры>'; data_json — полный снимок Record (см. сущность job). Строка-карточка не затирает ранее сохранённую деталь (проверка capture_kind).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| platform | `TEXT` | NOT NULL, PK | 'upwork'. |
| kind | `TEXT` | NOT NULL, PK | 'job'. |
| record_id | `TEXT` | NOT NULL, PK | Стабильный id вакансии '~<цифры>'. |
| title | `TEXT` | NOT NULL | Заголовок. |
| url | `TEXT` | NOT NULL | Канонический URL. |
| description | `TEXT` | NOT NULL | Описание/сниппет. |
| published_at | `TEXT` |  | ISO-8601 дата публикации (или NULL). |
| first_seen_at | `REAL` | NOT NULL | Unix-time первого наблюдения. |
| last_seen_at | `REAL` | NOT NULL | Unix-time последнего наблюдения. |
| data_json | `TEXT` | NOT NULL | JSON-снимок Record + capture_kind (поля job.data, см. сущность job). |

### observations

**Вид:** таблица (SQLite) · **Источник:** `store.py`

Общая таблица ядра: каждое сохранённое наблюдение (задача → сущность). Для Upwork platform='upwork', kind='job', record_id='~<цифры>', data_json — тот же снимок, что и records.data_json.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| task_id | `INTEGER` | NOT NULL, PK, FK→tasks.id | Задача, породившая наблюдение. |
| platform | `TEXT` | NOT NULL, PK | 'upwork'. |
| kind | `TEXT` | NOT NULL, PK | 'job'. |
| record_id | `TEXT` | NOT NULL, PK | '~<цифры>'. |
| data_json | `TEXT` | NOT NULL | Снимок Record + capture_kind. |

### collector_schema

**Вид:** таблица (SQLite) · **Источник:** `store.py`

Общая таблица ядра: версия схемы коллектора (текущая 2).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| version | `INTEGER` | NOT NULL | Номер версии схемы. |

### upwork_run

**Вид:** таблица (SQLite) · **Источник:** `upwork/db/api.py`

Таблица отдельной базы импорта Apify-формата (upwork-api.sqlite). Один запуск импорта сохранённого API-ответа.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `INTEGER` | PK AUTOINCREMENT | Идентификатор импорта. |
| started_at | `TEXT` | NOT NULL | ISO-8601 UTC начала импорта. |
| finished_at | `TEXT` |  | ISO-8601 UTC завершения. |
| cluster | `TEXT` |  | Метка кластера; здесь 'offline-api'. |
| request_json | `TEXT` | NOT NULL | JSON источника (file, sha256, method='saved_apify_api_response'). |
| returned_items | `INTEGER` |  | Число элементов в ответе. |
| unique_items | `INTEGER` |  | Число уникальных uid. |
| status | `TEXT` | NOT NULL | 'running'/'complete'. |
| error | `TEXT` |  | Ошибка импорта. |

### upwork_job

**Вид:** таблица (SQLite) · **Источник:** `upwork/db/api.py`

Таблица отдельной базы импорта Apify-формата: дедуплицированная вакансия (PK uid). Нормализация из Apify-полей описана в normalize(). Индексы: idx_upwork_job_created_at, idx_upwork_job_category.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| uid | `TEXT` | PK | Стабильный id ('~<цифры>'; из uid/id/jobId). |
| title | `TEXT` |  | Заголовок. |
| description | `TEXT` |  | Описание. |
| created_at | `TEXT` |  | Дата создания (createdAt/date_posted/postedOn). |
| published_at | `TEXT` |  | Дата публикации (publishedAt/date_posted/postedOn); добавляется ALTER при отсутствии. |
| url | `TEXT` |  | URL (externalLink/url). |
| category | `TEXT` |  | Категория (category/category_name). |
| skills_json | `TEXT` |  | JSON-список навыков. |
| fixed_budget | `REAL` |  | Фиксированный бюджет (budget.fixedBudget/price). |
| hourly_min | `REAL` |  | Мин. часовая ставка (budget.hourlyRate.min/price_min). |
| hourly_max | `REAL` |  | Макс. часовая ставка (budget.hourlyRate.max/price_max). |
| application_cost | `INTEGER` |  | Стоимость подачи (applicationCost). |
| experience_level | `TEXT` |  | Уровень опыта (vendor.experienceLevel/experience_level). |
| english_level | `TEXT` |  | Уровень английского (vendor.englishLevel/qual_pref_english). |
| client_country | `TEXT` |  | Страна клиента (client.countryCode/client_location). |
| client_payment_verified | `INTEGER` |  | Проверка оплаты клиента (0/1/NULL). |
| client_total_spent | `REAL` |  | Всего потрачено клиентом (stats.totalSpent/total_spent). |
| client_total_hires | `INTEGER` |  | Всего наймов (stats.totalHires/hires). |
| client_hire_rate | `REAL` |  | Процент найма (stats.hireRate/hire_rate). |
| client_avg_rate | `REAL` |  | Средняя ставка клиента (stats.avgRate/avg_hourly_rate). |
| raw_json | `TEXT` | NOT NULL | Полный сырой JSON элемента. |
| first_seen | `TEXT` | NOT NULL | ISO-8601 первого наблюдения. |
| last_seen | `TEXT` | NOT NULL | ISO-8601 последнего наблюдения. |

### upwork_observation

**Вид:** таблица (SQLite) · **Источник:** `upwork/db/api.py`

Таблица отдельной базы импорта Apify-формата: одно наблюдение вакансии в рамках импорта. Индекс: idx_upwork_observation_uid.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `INTEGER` | PK AUTOINCREMENT | Идентификатор наблюдения. |
| run_id | `INTEGER` | NOT NULL, FK→upwork_run.id | Импорт-источник. |
| uid | `TEXT` | NOT NULL | id вакансии '~<цифры>'. |
| observed_at | `TEXT` | NOT NULL | ISO-8601 UTC наблюдения. |
| raw_json | `TEXT` | NOT NULL | Сырой JSON элемента. |

### job

**Вид:** класс · **Источник:** `upwork/parser.py`

Центральная сущность площадки: вакансия/заказ Upwork (kind='job'). Материализуется в общей схеме как records/observations с platform='upwork', kind='job', record_id='~<цифры>'. Поля ниже объединяют верхнеуровневые поля Record и ключи сериализованного data_json (data). Категория отображается через server search (category2_uid/subcategory2_uid) и upwork_job.category.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `str` |  | record_id '~<цифры>' (canonical identity). |
| kind | `str` |  | Всегда 'job'. |
| title | `str` |  | Заголовок вакансии. |
| url | `str` |  | Канонический URL https://www.upwork.com/jobs/~ID. |
| description | `str` |  | Описание/сниппет. |
| published_at | `str \| None` |  | ISO-8601 публикации (JSON-LD datePosted / server publishTime). |
| data.capture_kind | `str` |  | 'listing' или 'detail' — из kind задачи; управляет приоритетом при конфликте records. |
| data.source_format | `str` |  | Формат источника (см. enum source_format). |
| data.source | `dict` |  | Сырой нативный источник (JSON-LD, Nuxt-объект, карточка HTML, сохранённый DOM-снимок). |
| data.normalized | `dict` |  | Нормализованные поля (normalized_job_detail или normalized_job_card). |
| data.current_terms | `dict` |  | Условия контракта (contract_terms). |
| data.scope | `str` |  | 'project_detail' / 'listing_card' / 'public_category_sample'. |
| data.detail_complete | `bool` |  | Деталь получена полностью. |
| data.client_history_expanded | `bool` |  | История клиента раскрыта. |
| data.attachments_downloaded | `bool` |  | Вложения скачаны. |
| data.main_text | `str \| None` |  | Полный текст <main> (деталь). |
| data.server_detail | `dict \| None` |  | Проекция __NUXT__ vuex.jobDetails (server_detail). |
| data.server_source | `dict \| None` |  | Нативный объект job из Nuxt/server search. |
| data.server_appearances | `list \| None` |  | Позиции появления в выдаче (position_on_page, source_path, source). |
| data.server_context | `dict \| None` |  | Контекст категории Nuxt (server_context). |
| data.structured | `dict \| None` |  | Нативные структурные поля Nuxt (structured_job). |
| data.reported_total | `int \| None` |  | Заявленное число вакансий в категории/поиске. |
| data.category_url | `str \| None` |  | URL категории. |
| data.search_page | `dict \| None` |  | Метаданные поисковой страницы (search_page). |
| data.visible_description | `str \| None` |  | Видимое описание при расхождении с серверным. |

### normalized_job_detail

**Вид:** класс · **Источник:** `upwork/parsing/detail.py`

Словарь-контракт нормализации детальной страницы вакансии (parse_dom_detail): из DOM-снимка/HTML извлекаются описание, условия, клиент, активность, навыки и атрибуты.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| job_id | `str` |  | '~<цифры>'. |
| job_uid | `str \| None` |  | Нативный job_uid из карточки/снимка. |
| title | `str` |  | Заголовок. |
| url | `str` |  | URL без query. |
| description | `str` |  | Текст описания (до блока контракта). |
| current_terms | `dict` |  | contract_terms. |
| client | `dict` |  | client_profile. |
| description_unit_prices | `list` |  | Список price_mention. |
| description_money_evidence | `list[str]` |  | Контексты денежных сумм в описании. |
| posted_relative_raw | `str \| None` |  | Сырой относительный срок 'Posted ...'. |
| published_at | `None` |  | Всегда None в DOM-нормализации; дата берётся из server/JSON-LD. |
| activity | `dict` |  | job_activity. |
| skills_raw | `str \| None` |  | Сырой блок 'Skills and Expertise'. |
| preferred_qualifications_raw | `str \| None` |  | Сырой блок 'Preferred qualifications'. |
| screening_questions_raw | `str \| None` |  | Сырые скрининговые вопросы. |
| contract_attributes | `dict` |  | contract_attributes. |
| client_attributes | `dict` |  | client_attributes. |
| page_links | `list` |  | Ссылки страницы [{text, href}]. |
| capture_completeness | `dict` |  | capture_completeness. |
| client_history_raw | `str \| None` |  | Сырой блок истории клиента. |
| history_complete | `bool` |  | История получена полностью (False). |
| job_payment_amount | `None` |  | Подтверждённая сумма оплаты (None). |
| evidence | `dict` |  | Сырые блоки {contract, client_profile, activity}. |
| parser_version | `str` |  | Версия парсера (FIELD_VERSION). |

### normalized_job_card

**Вид:** класс · **Источник:** `upwork/parsing/card.py`

Словарь-контракт нормализации карточки выдачи (parse_dom_card): заголовок, условия и клиент из шапки карточки.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| job_id | `str` |  | '~<цифры>'. |
| job_uid | `str \| None` |  | Нативный job_uid. |
| title | `str` |  | Заголовок. |
| url | `str` |  | URL. |
| description | `str \| None` |  | Сниппет описания. |
| current_terms | `dict` |  | contract_terms. |
| client | `dict` |  | client_profile. |
| posted_relative_raw | `str \| None` |  | 'Posted ...'. |
| published_at | `None` |  | Всегда None. |
| position | `str \| None` |  | Позиция карточки на странице (data-ev-position). |
| page | `str \| None` |  | Номер страницы (data-ev-page_number). |
| parser_version | `str` |  | Версия парсера. |

### contract_terms

**Вид:** класс · **Источник:** `upwork/parsing/common.py`

Словарь-контракт условий контракта (функция terms() / _terms()): модель, бюджет и часовые ставки, извлечённые из блока контракта/шапки. В варианте _terms ключ symbol переименован в display_symbol.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| model | `str \| None` |  | 'fixed' / 'hourly' / None (см. enum contract_model). |
| budget | `float \| None` |  | Фиксированный бюджет (Est. budget / Fixed-price). |
| hourly_min | `float \| None` |  | Нижняя граница часовой ставки. |
| hourly_max | `float \| None` |  | Верхняя граница часовой ставки. |
| currency | `None` |  | Всегда None (валюта не подтверждена). |
| symbol | `str \| None` |  | '$' при наличии суммы; в _terms переименован в display_symbol. |
| display_symbol | `str \| None` |  | Символ валюты в варианте _terms. |

### client_profile

**Вид:** класс · **Источник:** `upwork/parsing/common.py`

Словарь-контракт сведений о клиенте (функция client_fields()): расходы, рейтинг, верификация оплаты, наймы.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| total_spent | `dict \| None` |  | money_display (всего потрачено). |
| rating | `float \| None` |  | Рейтинг клиента. |
| payment_verified | `bool \| None` |  | True/False/None по маркерам 'Payment verified'/'not verified'. |
| total_hires | `int \| None` |  | Число наймов. |
| historical_hourly_average | `float \| None` |  | Историческая средняя ставка ($/hr). |

### money_display

**Вид:** класс · **Источник:** `upwork/parsing/common.py`

Словарь-контракт нормализованного денежного значения (money_display()).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| raw | `str` |  | Исходная строка суммы. |
| value | `float` |  | Числовое значение с учётом суффикса K/M/B. |
| approximate | `bool` |  | Приблизительно (суффикс или '+'). |
| lower_bound | `bool` |  | Нижняя граница (символ '+'). |
| currency | `None` |  | Всегда None. |
| symbol | `str` |  | '$'. |

### price_mention

**Вид:** класс · **Источник:** `upwork/parsing/common.py`

Элемент списка price_mentions(): обнаруженная в описании цена за единицу (per video/project/month/hour/…) с контекстом.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| amount_min | `float` |  | Минимальная сумма. |
| amount_max | `float` |  | Максимальная сумма (или = amount_min). |
| unit_raw | `str` |  | Единица (video/project/package/month/hour/…). |
| qualifier | `str` |  | 'up_to' / 'starting_from' / 'range' / 'quoted_amount'. |
| display_symbol | `str` |  | '$'. |
| currency | `str \| None` |  | 'USD' при явном указании, иначе None. |
| evidence | `str` |  | Совпавшая подстрока. |
| context | `str` |  | Окружающий контекст (±50/100 символов). |

### job_activity

**Вид:** класс · **Источник:** `upwork/parsing/detail.py`

Словарь-контракт активности по заказу (блок 'Activity on this job').

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| job_hires | `int \| None` |  | Наймы по заказу. |
| interviewing | `int \| None` |  | Число интервьюируемых. |
| proposals | `str \| None` |  | Сырая строка 'Proposals: ...'. |
| invites_sent | `int \| None` |  | Отправлено приглашений. |
| unanswered_invites | `int \| None` |  | Без ответа. |
| last_viewed_raw | `str \| None` |  | 'Last viewed by client: ...'. |

### contract_attributes

**Вид:** класс · **Источник:** `upwork/parsing/detail.py`

Словарь-контракт атрибутов контракта (из блока контракта).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| experience_level | `str \| None` |  | 'Entry Level' / 'Intermediate' / 'Expert'. |
| duration_raw | `str \| None` |  | Сырая длительность. |
| project_type | `str \| None` |  | Тип проекта (Project Type). |

### client_attributes

**Вид:** класс · **Источник:** `upwork/parsing/detail.py`

Словарь-контракт атрибутов клиента (из профиля).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| jobs_posted | `int \| None` |  | Опубликовано заказов. |
| hire_rate_percent | `int \| None` |  | Процент найма. |
| active_hires | `int \| None` |  | Активные наймы. |
| member_since_raw | `str \| None` |  | 'Member since ...'. |
| phone_verified | `bool \| None` |  | True при 'Phone number verified'. |

### server_detail

**Вид:** класс · **Источник:** `upwork/server_data.py`

Проекция наблюдаемого серверного состояния детали (__NUXT__ vuex.jobDetails) без исполнения JS: выбранные ключи payload + availability. Все значения из ответа job; пустая история/заявки не считается полным списком.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| job | `dict` |  | Нативный объект job (ciphertext, title, postedOn/publishTime/createdOn и пр.). |
| buyer | `dict \| None` |  | Покупатель. |
| openJobs | `dict \| None` |  | Открытые заказы. |
| similarJobs | `dict \| None` |  | Похожие заказы. |
| workHistory | `dict \| None` |  | История работы. |
| applicants | `dict \| None` |  | Заявки. |
| sands | `dict \| None` |  | Поля sands. |
| enterpriseJobAdditionalInfo | `dict \| None` |  | Доп. сведения enterprise-заказа. |
| teamUid | `dict \| None` |  | Команда. |
| isPhoneVerified | `dict \| None` |  | Верификация телефона. |
| clientSignals | `dict \| None` |  | Сигналы клиента. |
| availability | `dict` |  | availability (признаки неполноты). |

### availability

**Вид:** класс · **Источник:** `upwork/server_data.py`

Словарь-контракт признаков доступности/полноты серверного снимка детали.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| history_complete | `bool` |  | История получена полностью (False). |
| applicant_identities_complete | `bool` |  | Идентичности заявок полны (False). |
| attachments_downloaded | `bool` |  | Вложения скачаны (False). |
| unresolved | `list[str]` |  | Нерешённые пункты (напр. 'server_snapshot_only'). |

### search_page

**Вид:** класс · **Источник:** `upwork/server_data.py`

Метаданные поисковой страницы, сохраняемые в record.data['search_page'] (server_data.search): пейджинг, таксономия категорий и split-опции фильтров.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| paging | `dict` |  | paging (total/offset/count). |
| per_page | `int` |  | Число элементов на странице (jobsPerPage). |
| categories | `list` |  | Список taxonomy_category (category2_uid/subcategory2_uid). |
| split_options | `dict` |  | Разбиения фильтров {t: [...], contractor_tier: [...]}. |

### paging

**Вид:** класс · **Источник:** `upwork/server_data.py`

Словарь-контракт пейджинга поиска (total/offset/count).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| total | `int` |  | Всего результатов. |
| offset | `int` |  | Смещение = (page-1)*per_page. |
| count | `int` |  | Число элементов на текущей странице. |

### taxonomy_category

**Вид:** класс · **Источник:** `upwork/server_data.py`

Группа таксономии фильтров категорий (category2_uid) с подкатегориями.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| value | `str` |  | id категории (цифры). |
| label | `str \| None` |  | Название категории. |
| children | `list` |  | Подкатегории [{value, label}] (subcategory2_uid). |

### server_context

**Вид:** класс · **Источник:** `upwork/parsing/listing.py`

Контекст категории Nuxt (server_context в data): параметры поиска, маршрут навыка и счётчики.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| search_params | `dict` |  | Параметры поиска категории. |
| skill_route | `dict` |  | Маршрут навыка (params.skill = slug). |
| total_jobs | `int` |  | Всего вакансий в категории. |
| total_jobs_without_current | `int \| None` |  | Всего без текущей. |

### structured_job

**Вид:** класс · **Источник:** `upwork/parsing/listing.py`

Нативные структурные поля Nuxt-объекта job (record.data['structured']): денежные/временные значения сохраняются буквально, без интерпретации как подтверждённой ставки/даты.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| type | `any \| None` |  | Тип (Hourly/Fixed). |
| amount | `any \| None` |  | Сумма. |
| maxAmount | `any \| None` |  | Максимальная сумма. |
| createdOn | `any \| None` |  | Дата создания. |
| renewedOn | `any \| None` |  | Дата обновления. |
| ago | `any \| None` |  | Относительный срок. |
| ontologySkills | `any \| None` |  | Навыки онтологии. |
| engagement | `any \| None` |  | Вовлечённость. |
| durationLabel | `any \| None` |  | Метка длительности. |
| contractorTier | `any \| None` |  | Уровень исполнителя. |

### capture_completeness

**Вид:** класс · **Источник:** `upwork/crawl.mjs`

Объект полноты DOM-захвата детали: что раскрыто и что осталось нераскрытым.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| expansion_finished | `boolean` |  | Раскрытие завершено. |
| unresolved | `string[]` |  | Нераскрытые пункты (напр. 'history_control_remains', 'expansion_not_finished'). |
| unavailable | `string[]` |  | Недоступные части (напр. 'bid_range_requires_membership'). |
| expansions | `number \| undefined` |  | Число выполненных раскрытий. |
| history_scope | `string \| undefined` |  | Область истории. |
| jobs_in_progress_checked | `boolean` |  | Проверена секция 'Jobs in progress'. |

### dom_search_card

**Вид:** контракт / interface · **Источник:** `upwork/collect.mjs`

Карточка выдачи, извлечённая из DOM (collect.mjs/crawl.mjs, article[data-test=JobTile]).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| job_uid | `string` |  | data-ev-job-uid. |
| title | `string` |  | Текст h2 a. |
| url | `string` |  | href ссылки. |
| position | `string` |  | data-ev-position. |
| page | `string` |  | data-ev-page_number. |
| raw_text | `string` |  | innerText карточки. |
| description | `string \| null` |  | innerText [data-test~=JobDescription]. |

### dom_search_snapshot

**Вид:** контракт / interface · **Источник:** `upwork/crawl.mjs`

Сырой снимок поисковой страницы (crawl.mjs driver.search): карточки + пейджинг + ARIA.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| schema_version | `number` |  | 3. |
| kind | `string` |  | 'search'. |
| route_id | `string` |  | id маршрута scope. |
| page | `number` |  | Номер страницы. |
| method | `string` |  | 'hub_anonymous_playwright_dom'. |
| observed_at | `string` |  | ISO-8601 наблюдения. |
| url | `string` |  | Фактический URL. |
| cards | `dom_search_card[]` |  | Карточки. |
| pagination | `search_pagination` |  | Пейджинг. |
| aria_snapshot | `string` |  | ARIA-снимок main. |

### dom_detail_snapshot

**Вид:** контракт / interface · **Источник:** `upwork/crawl.mjs`

Сырой снимок детальной страницы (collect.mjs/crawl.mjs): main_text, ARIA, ссылки и полнота захвата.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| schema_version | `number` |  | 2 (collect) / 3 (crawl). |
| capture_version | `number` |  | 2 в crawl (расширенное раскрытие). |
| kind | `string` |  | 'detail'. |
| method | `string` |  | 'hub_anonymous_playwright_dom'. |
| job_id | `string` |  | '~<цифры>'. |
| job_uid | `string` |  | Нативный uid. |
| title | `string` |  | Заголовок. |
| card_title | `string` |  | Заголовок из карточки (crawl). |
| requested_url | `string` |  | Запрошенный URL. |
| url | `string` |  | Фактический URL. |
| observed_at | `string` |  | ISO-8601 наблюдения. |
| main_text | `string` |  | innerText <main>. |
| aria_snapshot | `string` |  | ARIA-снимок main. |
| links | `object[]` |  | Ссылки [{text, href}]. |
| capture_completeness | `capture_completeness` |  | Полнота захвата. |

### search_pagination

**Вид:** контракт / interface · **Источник:** `upwork/crawl.mjs`

Пейджинг поиска в снимке crawl.mjs.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| has_next | `boolean \| null` |  | Есть следующая страница (null при неоднозначности). |
| next_control_count | `number` |  | Число контролов 'Next page'. |
| current_page | `number \| null` |  | Текущая страница из 'Current page N of M'. |
| total_pages | `number \| null` |  | Всего страниц. |

### collect_state

**Вид:** контракт / interface · **Источник:** `upwork/collect.mjs`

Состояние пилотного коллектора (queue.json, schema_version 2): поиск + раскрытие деталей.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| schema_version | `number` |  | 2. |
| started_at | `string` |  | ISO-8601 старта. |
| query | `string` |  | Поисковый запрос (по умолч. 'video editing'). |
| sort | `string` |  | 'recency'. |
| limit | `number` |  | Лимит элементов (1..10). |
| min_navigation_interval_ms | `number` |  | Мин. интервал навигации. |
| max_attempts | `number` |  | Максимум попыток на элемент. |
| items | `collect_item[]` |  | Элементы. |
| discovery_complete | `boolean` |  | Поиск завершён. |
| blocked | `object \| null` |  | Блокировка {reason, job_id?}. |
| last_navigation_ms | `number` |  | Время последней навигации. |
| discovery_attempts | `number` |  | Попытки discovery. |
| search_url | `string` |  | URL поиска. |
| search_raw_file | `string` |  | Путь сырого снимка поиска. |
| discovered | `number` |  | Число найденных карточек. |
| skipped_known | `number` |  | Пропущено известных id. |

### collect_item

**Вид:** контракт / interface · **Источник:** `upwork/collect.mjs`

Элемент очереди коллектора (объединяет карточку + статус обработки).

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| job_uid | `string` |  | Нативный uid. |
| title | `string` |  | Заголовок. |
| url | `string` |  | URL. |
| position | `string` |  | Позиция. |
| page | `string` |  | Страница. |
| raw_text | `string` |  | Сырой текст. |
| description | `string \| null` |  | Описание. |
| job_id | `string` |  | '~<цифры>'. |
| card_observed_at | `string` |  | Время карточки. |
| status | `string` |  | item_status (pending/in_progress/captured/exhausted). |
| attempts | `number` |  | Попытки. |
| raw_file | `string` |  | Путь сырого файла. |
| observed_at | `string` |  | Время наблюдения. |
| last_error | `object \| null` |  | {at, message}. |

### crawl_state

**Вид:** контракт / interface · **Источник:** `upwork/crawl.mjs`

Состояние категорийного краулера (queue.json, schema_version 3): маршруты + элементы + раскрытие истории.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| schema_version | `number` |  | 3. |
| started_at | `string` |  | ISO-8601 старта. |
| scope | `collection_scope` |  | Область сбора. |
| routes | `crawl_route[]` |  | Маршруты поиска. |
| items | `crawl_item[]` |  | Элементы. |
| blocked | `object \| null` |  | Блокировка. |
| run_status | `string` |  | 'running'/'stopped'/'blocked'. |
| phase | `string` |  | collect_phase. |
| pid | `number` |  | PID процесса. |

### crawl_route

**Вид:** контракт / interface · **Источник:** `upwork/crawl.mjs`

Маршрут поиска краулера: параметры фильтров + прогресс пагинации.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| id | `string` |  | id маршрута (entry/expert/...). |
| label | `string` |  | Название. |
| params | `object` |  | Параметры поиска (subcategory2_uid, sort, contractor_tier, t, client_hires). |
| next_page | `number` |  | Следующая страница. |
| pages | `route_page[]` |  | Собранные страницы. |
| status | `string` |  | route_status (pending/search_exhausted/page_cap_reached/pagination_unknown). |
| attempts | `object` |  | Попытки по страницам {page: n}. |
| ended_at | `string \| undefined` |  | Время завершения. |
| allow_page_cap | `boolean` |  | Разрешить достижение page cap. |

### route_page

**Вид:** контракт / interface · **Источник:** `upwork/crawl.mjs`

Сохранённая страница поиска маршрута.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| page | `number` |  | Номер страницы. |
| observed_at | `string` |  | Время наблюдения. |
| raw_file | `string` |  | Путь сырого файла. |
| ids | `string[]` |  | Список job_id страницы. |
| pagination | `object` |  | Сырой pagination снимка. |

### crawl_item

**Вид:** контракт / interface · **Источник:** `upwork/crawl.mjs`

Элемент краулера: вакансия с историей обнаружений и статусом раскрытия.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| job_id | `string` |  | '~<цифры>'. |
| job_uid | `string` |  | Нативный uid. |
| title | `string` |  | Заголовок. |
| url | `string` |  | URL. |
| position | `string` |  | Позиция. |
| page | `string` |  | Страница. |
| raw_text | `string` |  | Сырой текст. |
| description | `string \| null` |  | Описание. |
| status | `string` |  | item_status (pending/captured/partial/unavailable/exhausted). |
| attempts | `number` |  | Попытки. |
| discoveries | `discovery[]` |  | История обнаружений. |
| raw_file | `string` |  | Путь сырого файла детали. |
| observed_at | `string` |  | Время наблюдения. |
| capture_version | `number \| undefined` |  | Версия захвата. |
| enrichment_reason | `string \| undefined` |  | Причина повторного раскрытия. |
| last_error | `object \| null` |  | Последняя ошибка. |

### discovery

**Вид:** контракт / interface · **Источник:** `upwork/crawl.mjs`

Одно обнаружение вакансии на странице поиска.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| route_id | `string` |  | Маршрут. |
| page | `number` |  | Страница. |
| observed_at | `string` |  | Время. |
| raw_file | `string` |  | Файл. |
| position | `string` |  | Позиция карточки. |

### coverage

**Вид:** контракт / interface · **Источник:** `upwork/crawl.mjs`

Отчёт о покрытии краулера (coverage.json): статусы, маршруты и признак полноты.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| scope | `string` |  | approved_scope. |
| updated_at | `string` |  | Время обновления. |
| run_status | `string` |  | Статус запуска. |
| phase | `string \| null` |  | Фаза. |
| unique_ids | `number` |  | Уникальных id. |
| statuses | `object` |  | Счётчики по статусам. |
| routes | `object[]` |  | Сводка маршрутов. |
| reachable_search_exhausted | `boolean` |  | Все маршруты исчерпаны. |
| all_discovered_details_captured | `boolean` |  | Все детали захвачены. |
| full_upwork_database_export | `boolean` |  | Всегда false (нет гарантии полного экспорта). |
| blocked | `object \| null` |  | Блокировка. |
| caveat | `string` |  | Оговорка покрытия. |

### collection_scope

**Вид:** контракт / interface · **Источник:** `upwork/collection-scope.json`

Контракт области сбора (collection-scope.json): категория 'Video & Animation', маршруты фильтров, разрешённые/запрещённые действия и оговорки полноты.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| schema_version | `number` |  | 1. |
| approved_scope | `string` |  | Утверждённая область (Video & Animation целиком). |
| routes | `object[]` |  | Маршруты [{id,label,params,allow_page_cap?}]. |
| min_action_interval_ms | `number` |  | Мин. интервал действий (15000). |
| max_attempts | `number` |  | Максимум попыток (2). |
| scope_of_information | `string[]` |  | Что собирается (карточки, описание, навыки, квалификации, скрининг, активность, профиль клиента, история, ссылки, DOM/ARIA). |
| excluded_actions | `string[]` |  | Запрещённые действия (заявки, сообщения, платежи, внешние ссылки, скачивание вложений). |
| coverage_caveat | `string` |  | Оговорка о неполноте экспорта. |
| discovery_first | `boolean` |  | Сначала discovery. |
| reference_count | `number` |  | Опорное число вакансий (13545). |
| reference_count_evidence | `string` |  | Путь доказательства счётчика. |
| partition_evidence | `string` |  | Путь доказательства разбиения. |
| partition_warning | `string` |  | Предупреждение о разбиении. |

### watch_state

**Вид:** класс · **Источник:** `upwork/watch.py`

Состояние планировщика Watch (schedule.json): контроль head-опроса, catchup-проходов, партиций и интервала опроса.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| version | `int` |  | 1. |
| source | `str` |  | SOURCE (канонический head-URL). |
| head_run | `str \| None` |  | id активного head-запуска. |
| head_due | `float` |  | Время следующего head-опроса. |
| poll_interval | `float` |  | Текущий интервал опроса. |
| last_head_ids | `list[str]` |  | id прошлой head-страницы. |
| sweep | `dict \| None` |  | Текущий catchup-sweep {run, boundary, overlap}. |
| deferred_sweeps | `list` |  | Отложенные sweep'ы. |
| partitions | `dict` |  | Карта partition (source → partition). |
| last_head_at | `float \| None` |  | Время последнего head. |
| head_cycles | `int` |  | Число head-циклов. |
| details_saved | `int` |  | Сохранено деталей. |
| pagination_revision | `int` |  | Ревизия пагинации (1). |
| head_arrival_rate_per_second | `float \| None` |  | Скорость появления вакансий. |
| new_jobs_last_head | `int \| None` |  | Новых за head-цикл. |
| publication_lag_samples | `int \| None` |  | Число замеров лага. |
| max_publication_to_detection_seconds | `float \| None` |  | Макс. лаг публикация→детект. |
| quarantined_detail_tasks | `list \| None` |  | Закреплённые detail-задачи. |
| quarantined_backfill_tasks | `list \| None` |  | Закреплённые backfill-задачи. |

### partition

**Вид:** класс · **Источник:** `upwork/watch.py`

Состояние одной партиции (разбиения) сбора по фильтрам таксономии.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| run | `str` |  | id run партиции (scope 'global_backfill'). |
| status | `str` |  | 'pending' / 'exhausted' / 'partitioned' / 'unresolved'. |
| pages | `int` |  | Число страниц. |
| reported_total | `int \| None` |  | Заявленный total. |
| capped | `bool` |  | Достигнут ли cap (total > offset+count). |

### parse_web_snapshot

**Вид:** класс · **Источник:** `upwork/parse_web.py`

Плоский контракт офлайн-разбора сохранённого публичного ответа web.open (parse_snapshot, VERSION 1.1). Повторные job_id становятся наблюдениями; похожие описания помечаются как возможные репосты, но не сливаются в одного клиента.

| Поле | Тип | Ограничения | Описание |
|---|---|---|---|
| job_id | `str` |  | Стабильный id из URL (~ или %7E). |
| url | `str` |  | URL без query. |
| title | `str` |  | Заголовок из '# ...'. |
| description | `str` |  | Текст описания (до блока карточки). |
| contract_model | `str \| None` |  | 'fixed' / 'hourly' / None (contract_model). |
| card_budget | `float \| None` |  | Фиксированный бюджет карточки. |
| hourly_min | `float \| None` |  | Мин. часовая ставка. |
| hourly_max | `float \| None` |  | Макс. часовая ставка. |
| card_currency | `None` |  | Всегда None (валюта не подтверждена). |
| card_display_symbol | `str \| None` |  | '$' при наличии суммы в карточке. |
| description_unit_prices | `list` |  | Цены за единицу из описания (price_mentions). |
| description_money_evidence | `list` |  | Контексты денежных сумм. |
| posted_relative_raw | `str \| None` |  | 'Posted ...'. |
| date_in_source_title | `str \| None` |  | ISO-дата из заголовка источника (posted <Месяц ДД, ГГГГ>). |
| published_at | `None` |  | Всегда None. |
| proposals_raw | `str \| None` |  | 'Proposals: ...'. |
| job_hires | `int \| None` |  | Наймы по заказу. |
| interviewing | `int \| None` |  | Интервьюируемые. |
| invites_sent | `int \| None` |  | Приглашения. |
| client_total_hires | `int \| None` |  | Наймы клиента. |
| client_total_spent_raw | `str \| None` |  | '$X total spent'. |
| job_payment_confirmed | `bool` |  | Всегда False (оплата не подтверждена). |
| job_payment_amount | `None` |  | Сумма подтверждённой оплаты (None). |
| skills | `list[str]` |  | Список навыков. |
| card_evidence | `str` |  | Сырой блок карточки. |
| activity_evidence | `str` |  | Сырой блок активности. |
| requirement_evidence_hints | `dict` |  | Хинты требований по правилам (input_materials, deliverables_scope, deadline, revisions, tools_costs). |
| semantic_review | `str` |  | 'pending; keyword excerpts are not interpreted requirements'. |
| warnings | `list[str]` |  | Предупреждения (снимок не равен дате публикации и т.п.). |
| possibly_open | `None` |  | Всегда None. |
| independent_buyer_confirmed | `bool` |  | Всегда False. |
| source_file | `str` |  | Путь исходного файла. |
| retrieved_at_utc | `str \| None` |  | Время извлечения. |
| retrieval_method | `str \| None` |  | Метод извлечения. |
| raw_sha256 | `str` |  | SHA-256 сырого текста. |
| parser_version | `str` |  | '1.1'. |
| observation_count | `int` |  | Число наблюдений (deduplicate). |
| possible_repost_ids | `list[str]` |  | Возможные репосты по схожести описания (deduplicate). |

### record_kind

**Вид:** enum / классификатор · **Источник:** `upwork/parser.py`

Значения kind для сохраняемой сущности (records/observations). Единственное значение для Upwork: 'job'.


### task_kind

**Вид:** enum / классификатор · **Источник:** `store.py`

Значения kind задачи очереди: 'listing' (страница выдачи/категория), 'detail' (раскрытие вакансии).


### task_status

**Вид:** enum / классификатор · **Источник:** `store.py`

Статусы задачи: 'pending', 'running', 'done', 'blocked', 'failed'.


### run_mode

**Вид:** enum / классификатор · **Источник:** `store.py`

Режимы запуска: 'live', 'replay'.


### run_scope

**Вид:** enum / классификатор · **Источник:** `upwork/watch.py`

Значения scope запусков Upwork: 'full' (HTTP collect), 'detail' (обогащение деталей), 'global_head' (head-опрос), 'global_catchup:<head_run_id>' (catchup), 'global_backfill' (партиция).


### collect_phase

**Вид:** enum / классификатор · **Источник:** `upwork/http.py`

Фазы HTTP-сбора: 'all', 'discovery' (только listing), 'details' (только detail), 'interleaved' (чередование listing/detail).


### watch_role

**Вид:** enum / классификатор · **Источник:** `upwork/watch.py`

Роли задач планировщика Watch: 'head', 'catchup', 'detail', 'backfill'.


### contract_model

**Вид:** enum / классификатор · **Источник:** `upwork/parsing/common.py`

Модель контракта (terms.model / parse_web.contract_model): 'fixed' (Fixed-price), 'hourly' (Hourly), None.


### object_type

**Вид:** enum / классификатор · **Источник:** `upwork/observations.py`

Типы публичного объекта страницы (public_page): 'job', 'category', 'category_directory' (/freelance-jobs), 'job_search' (/nx/search/jobs).


### route_status

**Вид:** enum / классификатор · **Источник:** `upwork/crawl.mjs`

Статусы маршрута краулера: 'pending', 'search_exhausted', 'page_cap_reached' (>=500 страниц), 'pagination_unknown'.


### item_status

**Вид:** enum / классификатор · **Источник:** `upwork/crawl.mjs`

Статусы элемента очереди collect/crawl: 'pending', 'in_progress', 'captured', 'partial', 'unavailable', 'exhausted'.


### source_format

**Вид:** enum / классификатор · **Источник:** `upwork/parser.py`

Форматы источника записи (record.data.source_format): 'listing_card', 'json_ld+html', 'html', 'nuxt_json', 'historical_dom_capture', 'nuxt_search+html'.


### capture_method

**Вид:** enum / классификатор · **Источник:** `upwork/parsing/detail.py`

Поддерживаемые методы захвата DOM (parse_dom_detail): 'authenticated_playwright_dom', 'chrome_extension_dom', 'hub_anonymous_playwright_dom', 'hub_http_html'.


### http_reason

**Вид:** enum / классификатор · **Источник:** `upwork/observations.py`

Канонические коды причин HTTP-ошибок (HTTP_REASONS): 'browser_challenge', 'solver_lease_too_short', 'solver_external_endpoint_missing', 'solver_ip_unverified', 'solver_ip_changed', 'request_timeout', 'response_timeout', 'response_too_large', 'redirect_location_missing', 'redirect_limit', 'solver_unsettled', 'upwork_route_cooling_down', 'upwork_cloudflare_route_blocked', 'upwork_job_private_listing', 'solver_route_network_failure', а также коды SolverError (ERROR_CAPTCHA_UNSOLVABLE, ERROR_NO_SLOT_AVAILABLE, ERROR_ZERO_BALANCE, ERROR_KEY_DOES_NOT_EXIST, ERROR_PROXY_CONNECTION_FAILED).


### parse_reason

**Вид:** enum / классификатор · **Источник:** `upwork/observations.py`

Канонические коды ошибок разбора (PARSE_REASONS), напр. 'upwork_browser_challenge', 'upwork_listing_contract_missing', 'upwork_nuxt_data_missing', 'upwork_project_detail_missing', 'upwork_job_no_longer_available', 'upwork_job_private_listing', 'upwork_server_detail_invalid', 'upwork_server_search_paging_invalid', 'upwork_nuxt_job_identity_mismatch' и др.


### route_rank

**Вид:** enum / классификатор · **Источник:** `upwork/polite.py`

Ранги пригодности маршрута (upwork_route_rank): ROUTE_CLEAR, ROUTE_PASSED, ROUTE_UNCHECKED, ROUTE_ERROR.


