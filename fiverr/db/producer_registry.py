"""Registered producer -> run/observation -> every dependent data row. Additive v6 extension."""

from pathlib import Path
from . import observations as store

PARSERS = {
    "fiverr_search": (
        "search.py",
        "Поисковые карточки",
        "Получает поисковые выдачи Fiverr для исследования услуг, сохраняет карточки, позиции и исходные ответы.",
    ),
    "fiverr_categories": (
        "catalogue.py",
        "Категорийные карточки",
        "Получает карточки из выбранных категорий Fiverr, сохраняет страницы и позиции, наполняет общую исследовательскую базу.",
    ),
    "fiverr_gig_details": (
        "gig_loader.py -> parser.py -> gig_writer.py",
        "Подробные гиги",
        "Загружает публичный JSON отдельного гига, разбирает его и записывает поля, пакеты, отзывы и ссылки на медиа.",
    ),
    "fiverr_details": (
        "details.py",
        "Пакетный сбор подробных гигов",
        "Обрабатывает список ссылок на гиги через файловые loader/parser/writer для наполнения общей базы.",
    ),
    "fiverr_pipeline": (
        "pipeline.py",
        "Связной поиск и подробные гиги",
        "Выполняет поиск, выбранные загрузки подробных гигов и запись результатов единого сбора.",
    ),
    "fiverr_bulk_details": (
        "bulk_details.py",
        "Асинхронный пакет подробных гигов",
        "Параллельно загружает подробные гиги по выбранному списку карточек; сохраняет сырой JSON на диске, затем разбирает и записывает в общую базу.",
    ),
}


def register_parser(db, key, entrypoint, name, purpose):
    if not all(isinstance(v, str) and v.strip() for v in (key, entrypoint, name, purpose)):
        raise ValueError("parser_identity_and_purpose_required")
    description = (
        "Локальный программный сборщик проекта пользователя, разработанный и обслуживаемый Codex. "
        "Кто: "
        + key
        + ". Код: "
        + entrypoint
        + ". Что и зачем: "
        + purpose
        + " Данные используются для исследования рынка Fiverr и истории предложений. Транспортный провайдер хранится отдельно от производителя данных."
    )
    sid = store.ensure_source(
        db,
        "parser",
        key,
        name=name,
        locator=str(Path(__file__).parents[1] / "internals" / entrypoint.split(" -> ")[0]),
        metadata={
            "program_key": key,
            "entrypoint": entrypoint,
            "operator": "user_project",
            "maintainer": "Codex",
        },
        provenance_description=description,
    )
    db.execute(
        "INSERT INTO producer_registry VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING",
        (sid, key, "parsing", store.utc(), "explicit_program_registration"),
    )
    return sid


def install(db):
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='producer_registry_ready' AND type='view'"
    ).fetchone():
        install_media(db)
        install_explicit_guard(db)
        return
    db.execute("""CREATE TABLE producer_registry(source_id INTEGER PRIMARY KEY REFERENCES sources,
        program_key TEXT UNIQUE,origin_family TEXT NOT NULL CHECK(origin_family IN('parsing','downloaded_dataset','manual_or_unknown')),
        registered_at TEXT NOT NULL,identity_basis TEXT NOT NULL)""")
    db.execute(
        """CREATE TABLE producer_rules(scope TEXT NOT NULL CHECK(scope IN('observation','run')),
        kind TEXT NOT NULL,producer_source_id INTEGER NOT NULL REFERENCES producer_registry(source_id),PRIMARY KEY(scope,kind))"""
    )
    db.execute(
        """CREATE TABLE run_producers(run_id TEXT PRIMARY KEY REFERENCES collection_runs,
        producer_source_id INTEGER NOT NULL REFERENCES producer_registry(source_id),registered_at TEXT NOT NULL,identity_basis TEXT NOT NULL)"""
    )
    db.execute(
        """CREATE TABLE observation_producers(observation_id TEXT PRIMARY KEY REFERENCES observations,
        producer_source_id INTEGER NOT NULL REFERENCES producer_registry(source_id),registered_at TEXT NOT NULL,identity_basis TEXT NOT NULL)"""
    )
    ids = {key: register_parser(db, key, *args) for key, args in PARSERS.items()}
    rules = {
        "observation": {
            "search_page": "fiverr_search",
            "category_page": "fiverr_categories",
            "gig_detail": "fiverr_gig_details",
        },
        "run": {
            "search": "fiverr_search",
            "category": "fiverr_categories",
            "category_collection": "fiverr_categories",
            "details": "fiverr_details",
            "pipeline": "fiverr_pipeline",
            "bulk_details": "fiverr_bulk_details",
        },
    }
    for scope, mapping in rules.items():
        for kind, key in mapping.items():
            db.execute("INSERT INTO producer_rules VALUES(?,?,?)", (scope, kind, ids[key]))
    db.execute(
        """INSERT INTO producer_registry SELECT source_id,NULL,
        CASE WHEN source_type IN('external_dataset','file_import') THEN 'downloaded_dataset' ELSE 'manual_or_unknown' END,
        ?, 'existing_source_registration' FROM sources WHERE source_type IN('external_dataset','file_import','manual')""",
        (store.utc(),),
    )
    db.execute("""CREATE TRIGGER register_dataset_source AFTER INSERT ON sources
        WHEN NEW.source_type IN('external_dataset','file_import','manual') BEGIN
        INSERT INTO producer_registry VALUES(NEW.source_id,NULL,
        CASE WHEN NEW.source_type IN('external_dataset','file_import') THEN 'downloaded_dataset' ELSE 'manual_or_unknown' END,
        strftime('%Y-%m-%dT%H:%M:%fZ','now'),'source_registered_before_data'); END""")
    # A registered archive/manual source takes priority; otherwise resolve an explicitly registered run or known module.
    run_expression = """COALESCE(
      (SELECT source_id FROM producer_registry WHERE source_id=NEW.source_id),
      (SELECT source_id FROM producer_registry WHERE program_key=json_extract(NEW.config_json,'$.producer_key')),
      (SELECT producer_source_id FROM producer_rules WHERE scope='run' AND kind=NEW.kind))"""
    observation_expression = """COALESCE(
      (SELECT source_id FROM producer_registry WHERE source_id=NEW.source_id),
      (SELECT producer_source_id FROM run_producers WHERE run_id=NEW.run_id),
      (SELECT producer_source_id FROM producer_rules WHERE scope='observation' AND kind=NEW.kind))"""
    for table, key, expression, destination in [
        ("collection_runs", "run_id", run_expression, "run_producers"),
        ("observations", "observation_id", observation_expression, "observation_producers"),
    ]:
        db.execute(f"""CREATE TRIGGER require_registered_producer_{table} BEFORE INSERT ON {table}
          WHEN {expression} IS NULL BEGIN SELECT RAISE(ABORT,'producer_not_registered'); END""")
        db.execute(
            f"""CREATE TRIGGER attach_registered_producer_{table} AFTER INSERT ON {table} BEGIN
          INSERT INTO {destination} VALUES(NEW.{key},{expression},strftime('%Y-%m-%dT%H:%M:%fZ','now'),'registered_before_insert'); END"""
        )
    # Existing acquisitions retain their original source and dates. Backfill is explicitly labelled.
    for table, key, expression, destination in [
        ("collection_runs", "run_id", run_expression, "run_producers"),
        ("observations", "observation_id", observation_expression, "observation_producers"),
    ]:
        expr = expression.replace("NEW.", "old.")
        missing = db.execute(f"SELECT count(*) FROM {table} old WHERE {expr} IS NULL").fetchone()[0]
        if missing:
            raise ValueError("unmapped_historical_producer")
        db.execute(
            f"""INSERT INTO {destination} SELECT old.{key},{expr},?,'historical_mapping_from_source_and_run_kind'
          FROM {table} old""",
            (store.utc(),),
        )
    store.freeze(
        db, ["producer_registry", "producer_rules", "run_producers", "observation_producers"]
    )
    db.execute(
        """CREATE INDEX observation_producers_by_source ON observation_producers(producer_source_id)"""
    )
    db.execute(
        """CREATE VIEW observation_provenance AS SELECT o.*,p.producer_source_id,r.origin_family,
        r.program_key,s.name AS producer_name,s.provenance_description AS producer_description,
        p.registered_at AS producer_link_registered_at,p.identity_basis AS producer_identity_basis
        FROM observations o JOIN observation_producers p USING(observation_id)
        JOIN producer_registry r ON r.source_id=p.producer_source_id JOIN sources s ON s.source_id=p.producer_source_id"""
    )
    db.execute(
        """CREATE VIEW gig_provenance AS SELECT g.*,p.source_id AS context_source_id,p.producer_source_id,
        p.origin_family,p.program_key,p.producer_name,p.producer_description,p.observed_at,p.loaded_at,p.run_id,
        p.producer_identity_basis FROM gigs g JOIN observation_provenance p USING(observation_id)"""
    )
    db.execute("CREATE VIEW producer_registry_ready AS SELECT 1 AS version")
    install_media(db)
    install_explicit_guard(db)


def install_explicit_guard(db):
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS reject_unknown_explicit_producer BEFORE INSERT ON collection_runs
      WHEN json_extract(NEW.config_json,'$.producer_key') IS NOT NULL AND NOT EXISTS(
      SELECT 1 FROM producer_registry WHERE program_key=json_extract(NEW.config_json,'$.producer_key'))
      BEGIN SELECT RAISE(ABORT,'producer_not_registered'); END"""
    )


def install_media(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='download_event_producers'").fetchone():
        return
    sid = register_parser(
        db,
        "fiverr_media",
        "media.py",
        "Загрузчик медиа Fiverr",
        "Скачивает доступные медиа по сохранённым ссылкам, проверяет файлы и регистрирует скачивание либо повторное использование локального файла.",
    )
    db.execute(
        """CREATE TABLE download_event_producers(download_id TEXT PRIMARY KEY REFERENCES download_events,
        producer_source_id INTEGER NOT NULL REFERENCES producer_registry(source_id),registered_at TEXT NOT NULL,identity_basis TEXT NOT NULL)"""
    )
    db.execute(
        "INSERT INTO download_event_producers SELECT download_id,?,?,? FROM download_events",
        (sid, store.utc(), "historical_mapping_from_download_module"),
    )
    db.execute(
        f"""CREATE TRIGGER register_media_producer AFTER INSERT ON download_events BEGIN
        INSERT INTO download_event_producers VALUES(NEW.download_id,{sid},strftime('%Y-%m-%dT%H:%M:%fZ','now'),'registered_before_insert'); END"""
    )
    store.freeze(db, ["download_event_producers"])
    parts = []
    for table, key in [
        ("observations", "observation_id"),
        ("search_pages", "observation_id"),
        *[
            (t, "row_id")
            for t in (
                "users",
                "sellers",
                "gigs",
                "categories",
                "gig_categories",
                "reviews",
                "media",
                "media_links",
                "search_hits",
            )
        ],
    ]:
        parts.append(
            f"SELECT '{table}' AS table_name,r.{key} AS record_id,p.producer_source_id FROM {table} r JOIN observation_producers p USING(observation_id)"
        )
    parts.append(
        "SELECT 'download_events',download_id,producer_source_id FROM download_event_producers"
    )
    parts.append("SELECT 'collection_runs',run_id,producer_source_id FROM run_producers")
    for table, key in [("run_events", "event_id"), ("attempt_events", "event_id")]:
        parts.append(
            f"SELECT '{table}',e.{key},p.producer_source_id FROM {table} e JOIN run_producers p USING(run_id)"
        )
    db.execute(
        """CREATE VIEW record_producer_sources AS SELECT x.*,s.name AS producer_name,
        s.provenance_description,r.origin_family,r.program_key FROM ("""
        + " UNION ALL ".join(parts)
        + """) x
        JOIN producer_registry r ON r.source_id=x.producer_source_id JOIN sources s ON s.source_id=x.producer_source_id"""
    )
