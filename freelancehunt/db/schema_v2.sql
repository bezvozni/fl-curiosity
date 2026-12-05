-- Freelancehunt result database, version 2 (PRAGMA user_version = 2).
--
-- Current-state tables are keyed by the site's own ids: project_id, bid_id, the login from a
-- profile URL, the portfolio work id and the file's sha256. Each saved entity also has a
-- journal <entity>_snapshots: a row is added only when the content hash changes; an
-- identical observation moves last_seen_at of the latest row. The hash leaves out the
-- observation time. A new schema version starts from an empty database; there are no
-- migrations here.

CREATE TABLE IF NOT EXISTS projects (
    project_id INTEGER PRIMARY KEY CHECK(project_id > 0),
    url TEXT NOT NULL,
    title TEXT,
    description TEXT,
    budget TEXT,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    content_hash TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS project_snapshots (
    project_id INTEGER NOT NULL REFERENCES projects(project_id),
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(project_id, observed_at)
) WITHOUT ROWID;

-- A profile seen only as a link (bid author, project employer) has no data_json yet.
CREATE TABLE IF NOT EXISTS freelancers (
    login TEXT PRIMARY KEY,
    profile_id INTEGER,
    url TEXT NOT NULL,
    name TEXT,
    data_json TEXT CHECK(data_json IS NULL OR json_valid(data_json)),
    content_hash TEXT,
    first_seen_at TEXT NOT NULL,
    observed_at TEXT,
    last_seen_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS freelancers_profile_id ON freelancers(profile_id)
    WHERE profile_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS freelancer_snapshots (
    login TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(login, observed_at)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS employers (
    login TEXT PRIMARY KEY,
    profile_id INTEGER,
    url TEXT NOT NULL,
    name TEXT,
    data_json TEXT CHECK(data_json IS NULL OR json_valid(data_json)),
    content_hash TEXT,
    first_seen_at TEXT NOT NULL,
    observed_at TEXT,
    last_seen_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS employers_profile_id ON employers(profile_id)
    WHERE profile_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS employer_snapshots (
    login TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(login, observed_at)
) WITHOUT ROWID;

-- The same profile_id under a new login: references move to the new login.
CREATE TABLE IF NOT EXISTS login_changes (
    role TEXT NOT NULL CHECK(role IN ('freelancer','employer')),
    profile_id INTEGER NOT NULL,
    old_login TEXT NOT NULL,
    new_login TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    PRIMARY KEY(role, profile_id, old_login, new_login)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS project_employers (
    project_id INTEGER NOT NULL REFERENCES projects(project_id),
    employer_login TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(project_id, employer_login)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS project_employers_employer ON project_employers(employer_login);

CREATE TABLE IF NOT EXISTS bids (
    bid_id INTEGER PRIMARY KEY CHECK(bid_id > 0),
    project_id INTEGER NOT NULL REFERENCES projects(project_id),
    freelancer_login TEXT NOT NULL,
    url TEXT,
    amount INTEGER,
    budget_text TEXT,
    days INTEGER,
    duration_text TEXT,
    published_at TEXT,
    text TEXT,
    rating INTEGER,
    has_plus INTEGER,
    positive_reviews TEXT,
    negative_reviews TEXT,
    public_text TEXT,
    links_json TEXT,
    author_statistics_json TEXT,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    content_hash TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS bids_project ON bids(project_id);
CREATE INDEX IF NOT EXISTS bids_freelancer ON bids(freelancer_login);

CREATE TABLE IF NOT EXISTS bid_snapshots (
    bid_id INTEGER NOT NULL REFERENCES bids(bid_id),
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(bid_id, observed_at)
) WITHOUT ROWID;

-- Portfolio works. A work seen only in a list has no data_json until its own page is saved.
CREATE TABLE IF NOT EXISTS works (
    work_id INTEGER PRIMARY KEY CHECK(work_id > 0),
    freelancer_login TEXT,
    project_id INTEGER,
    bid_id INTEGER,
    title TEXT,
    description TEXT,
    source_url TEXT,
    data_json TEXT CHECK(data_json IS NULL OR json_valid(data_json)),
    content_hash TEXT,
    first_seen_at TEXT NOT NULL,
    observed_at TEXT,
    last_seen_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS works_freelancer ON works(freelancer_login);

CREATE TABLE IF NOT EXISTS work_snapshots (
    work_id INTEGER NOT NULL REFERENCES works(work_id),
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(work_id, observed_at)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS category_groups (
    group_id INTEGER PRIMARY KEY CHECK(group_id > 0),
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS categories (
    category_id INTEGER PRIMARY KEY CHECK(category_id > 0),
    name TEXT NOT NULL,
    group_id INTEGER REFERENCES category_groups(group_id)
);

CREATE TABLE IF NOT EXISTS project_categories (
    project_id INTEGER NOT NULL REFERENCES projects(project_id),
    category_id INTEGER NOT NULL CHECK(category_id > 0),
    PRIMARY KEY(project_id, category_id)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS project_categories_category ON project_categories(category_id);

-- Downloaded content, one row per distinct file.
CREATE TABLE IF NOT EXISTS files (
    sha256 TEXT PRIMARY KEY CHECK(length(sha256) = 64),
    size_bytes INTEGER NOT NULL CHECK(size_bytes > 0),
    mime_type TEXT,
    local_path TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

-- What each URL served. A URL may serve new content later; a failed download has no sha256.
CREATE TABLE IF NOT EXISTS file_urls (
    url TEXT NOT NULL,
    sha256 TEXT REFERENCES files(sha256),
    status TEXT NOT NULL CHECK(status IN ('downloaded','error')),
    http_status INTEGER,
    error TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    CHECK((status = 'downloaded') = (sha256 IS NOT NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS file_urls_content ON file_urls(url, sha256)
    WHERE sha256 IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS file_urls_failed ON file_urls(url) WHERE sha256 IS NULL;
CREATE INDEX IF NOT EXISTS file_urls_sha256 ON file_urls(sha256);

-- Which project, bid or work a file URL belongs to.
CREATE TABLE IF NOT EXISTS attachments (
    owner_kind TEXT NOT NULL CHECK(owner_kind IN ('project','bid','work','freelancer')),
    owner_key TEXT NOT NULL,
    url TEXT NOT NULL,
    role TEXT,
    original_name TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(owner_kind, owner_key, url)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS attachments_url ON attachments(url);

CREATE TABLE IF NOT EXISTS acquisition_receipts (
    acquisition_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    result_json TEXT NOT NULL
);
