CREATE TABLE IF NOT EXISTS "bids" (
                record_id INTEGER PRIMARY KEY REFERENCES records(id),
                bid_id INTEGER NOT NULL,
                project_id INTEGER NOT NULL, project_record_id INTEGER NOT NULL REFERENCES projects(record_id),
                freelancer_id INTEGER NOT NULL REFERENCES freelancers(record_id),
                url TEXT NOT NULL, amount INTEGER, budget_text TEXT, days INTEGER,
                duration_text TEXT, published_at TEXT, text TEXT, links_json TEXT NOT NULL,
                rating INTEGER, has_plus INTEGER, author_statistics_json TEXT NOT NULL,
                positive_reviews TEXT, negative_reviews TEXT, public_text TEXT,
                observed_at TEXT NOT NULL, data_json TEXT NOT NULL,
                attachment TEXT CHECK(attachment IS NULL OR json_valid(attachment)));

CREATE TABLE IF NOT EXISTS downloaded_files (
    record_id INTEGER PRIMARY KEY REFERENCES records(id),
    collection_record_id INTEGER NOT NULL REFERENCES file_collections(record_id),
    source_url TEXT NOT NULL,
    source_work_id INTEGER,
    role TEXT NOT NULL,
    original_name TEXT,
    local_path TEXT,
    mime_type TEXT,
    size_bytes INTEGER CHECK(size_bytes >= 0),
    sha256 TEXT,
    status TEXT NOT NULL CHECK(status IN ('downloaded','error')),
    http_status INTEGER,
    error TEXT,
    observed_at TEXT NOT NULL,
    data_json TEXT NOT NULL,
    CHECK(status != 'downloaded' OR (local_path IS NOT NULL AND sha256 IS NOT NULL AND size_bytes > 0))
);

CREATE TABLE IF NOT EXISTS "employers" (
                    record_id INTEGER PRIMARY KEY REFERENCES records(id),
                    url TEXT NOT NULL, name TEXT, observed_at TEXT NOT NULL, profile_id INTEGER,
                    data_json TEXT CHECK(data_json IS NULL OR json_valid(data_json)));

CREATE TABLE IF NOT EXISTS file_collections (
    record_id INTEGER PRIMARY KEY REFERENCES records(id),
    kind TEXT NOT NULL CHECK(kind IN ('showcase','portfolio','project_files','bid_files')),
    source_url TEXT NOT NULL,
    source_id INTEGER NOT NULL,
    project_id INTEGER,
    bid_id INTEGER,
    project_record_id INTEGER REFERENCES projects(record_id),
    freelancer_record_id INTEGER REFERENCES freelancers(record_id),
    employer_record_id INTEGER REFERENCES employers(record_id),
    bid_record_id INTEGER REFERENCES bids(record_id),
    title TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    complete INTEGER NOT NULL CHECK(complete IN (0,1)),
    access TEXT NOT NULL,
    data_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS file_references (
    record_id INTEGER PRIMARY KEY REFERENCES records(id),
    collection_record_id INTEGER NOT NULL REFERENCES file_collections(record_id),
    source_url TEXT NOT NULL,
    kind TEXT NOT NULL,
    name TEXT,
    observed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS "freelancers" (
                    record_id INTEGER PRIMARY KEY REFERENCES records(id),
                    url TEXT NOT NULL, name TEXT, observed_at TEXT NOT NULL, profile_id INTEGER,
                    data_json TEXT CHECK(data_json IS NULL OR json_valid(data_json)));

CREATE TABLE IF NOT EXISTS showcase (
    record_id INTEGER PRIMARY KEY REFERENCES records(id),
    collection_record_id INTEGER UNIQUE REFERENCES file_collections(record_id),
    source_work_id INTEGER NOT NULL,
    freelancer_record_id INTEGER REFERENCES freelancers(record_id),
    title TEXT NOT NULL,
    description TEXT,
    source_url TEXT,
    observed_at TEXT NOT NULL,
    native_json TEXT NOT NULL,
    project_record_id INTEGER REFERENCES projects(record_id),
    bid_record_id INTEGER REFERENCES bids(record_id),
    attachment TEXT CHECK(attachment IS NULL OR json_valid(attachment))
);

CREATE TABLE IF NOT EXISTS "project_employers" (
                record_id INTEGER PRIMARY KEY REFERENCES records(id),
                project_id INTEGER NOT NULL,
                project_record_id INTEGER NOT NULL REFERENCES projects(record_id),
                employer_id INTEGER NOT NULL REFERENCES "employers"(record_id));

CREATE TABLE IF NOT EXISTS "projects" (
        url TEXT NOT NULL,
        project_id INTEGER NOT NULL,
        record_id INTEGER PRIMARY KEY REFERENCES records(id)
    , title TEXT, description TEXT, budget TEXT, observed_at TEXT, bids_summary_json TEXT, data_json TEXT,
        attachment TEXT CHECK(attachment IS NULL OR json_valid(attachment)));

CREATE TABLE IF NOT EXISTS records (
        id INTEGER PRIMARY KEY,
        created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
    );

CREATE INDEX IF NOT EXISTS bids_bid_id_history ON bids(bid_id);

CREATE INDEX IF NOT EXISTS bids_project_record_id_history ON bids(project_record_id);

CREATE INDEX IF NOT EXISTS downloaded_files_collection ON downloaded_files(collection_record_id);

CREATE INDEX IF NOT EXISTS employers_url_history ON employers(url);

CREATE INDEX IF NOT EXISTS file_collections_source_history ON file_collections(kind,source_id);

CREATE INDEX IF NOT EXISTS freelancers_url_history ON freelancers(url);

CREATE INDEX IF NOT EXISTS showcase_source_history ON showcase(source_work_id);

CREATE INDEX IF NOT EXISTS projects_project_id_history ON projects(project_id);


CREATE TABLE IF NOT EXISTS category_groups (
    group_id INTEGER PRIMARY KEY CHECK(group_id > 0),
    name TEXT NOT NULL,
    llm_context TEXT
);
CREATE TABLE IF NOT EXISTS categories (
    category_id INTEGER PRIMARY KEY CHECK(category_id > 0),
    name TEXT NOT NULL,
    group_id INTEGER NOT NULL REFERENCES category_groups(group_id),
    llm_context TEXT
);

CREATE TABLE IF NOT EXISTS project_categories (
    record_id INTEGER PRIMARY KEY REFERENCES records(id),
    project_record_id INTEGER NOT NULL REFERENCES projects(record_id),
    category_id INTEGER NOT NULL REFERENCES categories(category_id),
    UNIQUE(project_record_id, category_id)
);

CREATE INDEX IF NOT EXISTS project_categories_category ON project_categories(category_id, project_record_id);
