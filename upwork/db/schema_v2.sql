-- Upwork result database, version 2 (PRAGMA user_version = 2).
--
-- Current state is keyed by Upwork's own job id (the "~0..." ciphertext in a job URL).
-- Journals (fl_curiosity/snapshots.py): job_snapshots for job pages, job_card_snapshots for
-- search cards; a row is added only when the content changes, an identical observation
-- moves last_seen_at of the latest row. Search positions are a history of their own: one
-- row per observed card position. A new version starts from an empty database; the older
-- upwork-orders.sqlite, upwork-project-details.sqlite and upwork-catalogue.sqlite stay as
-- they are. Times are ISO 8601 UTC.

-- A job seen only in search has detail_observed_at NULL; its card data is in card_json.
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY CHECK(job_id GLOB '~[0-9]*'),
    url TEXT NOT NULL,
    title TEXT,
    description TEXT,
    published_at TEXT,
    contract_model TEXT,
    budget REAL,
    hourly_min REAL,
    hourly_max REAL,
    card_json TEXT CHECK(card_json IS NULL OR json_valid(card_json)),
    data_json TEXT CHECK(data_json IS NULL OR json_valid(data_json)),
    content_hash TEXT,
    availability TEXT CHECK(availability IN ('available','no_longer_available','private')),
    first_seen_at TEXT NOT NULL,
    card_observed_at TEXT,
    detail_observed_at TEXT,
    last_seen_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS jobs_published ON jobs(published_at);

-- Job pages: the parsed record with the native JSON-LD and server state of the page.
CREATE TABLE IF NOT EXISTS job_snapshots (
    job_id TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(job_id, observed_at)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS job_card_snapshots (
    job_id TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(job_id, observed_at)
) WITHOUT ROWID;

-- A search is its URL without the page number; one row per page fetch.
CREATE TABLE IF NOT EXISTS search_pages (
    search_url TEXT NOT NULL,
    page INTEGER NOT NULL CHECK(page > 0),
    observed_at TEXT NOT NULL,
    total INTEGER,
    per_page INTEGER,
    card_count INTEGER NOT NULL,
    PRIMARY KEY(search_url, page, observed_at)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS search_positions (
    search_url TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    position INTEGER NOT NULL CHECK(position > 0),
    job_id TEXT NOT NULL,
    PRIMARY KEY(search_url, observed_at, position)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS search_positions_job ON search_positions(job_id);
