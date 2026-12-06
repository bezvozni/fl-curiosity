-- Fiverr result database, version 7 (PRAGMA user_version = 7).
--
-- Current-state tables are keyed by Fiverr's own ids: gig_id, the seller's username (with
-- the numeric seller_id once seen), review id, category id, portfolio project id, and a
-- listing by its URL without the page number. Each saved entity has a journal
-- <entity>_snapshots: a row is added only when the content changes; an identical
-- observation moves last_seen_at of the latest row (fl_curiosity/snapshots.py).
-- Listing positions are a history of their own: one row per observed card position.
-- A new version starts from an empty database; v6 (fiverr.sqlite, fiverr-catalogue.sqlite)
-- is left as it is. Times are ISO 8601 UTC.

-- A gig seen only as a listing card has detail_observed_at NULL and data_json NULL.
CREATE TABLE IF NOT EXISTS gigs (
    gig_id INTEGER PRIMARY KEY CHECK(gig_id > 0),
    url TEXT NOT NULL,
    seller_username TEXT,
    seller_id INTEGER,
    title TEXT,
    category_id INTEGER,
    sub_category_id INTEGER,
    nested_sub_category_id INTEGER,
    data_json TEXT CHECK(data_json IS NULL OR json_valid(data_json)),
    content_hash TEXT,
    first_seen_at TEXT NOT NULL,
    detail_observed_at TEXT,
    last_seen_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS gigs_seller ON gigs(seller_username);

-- Gig pages: the normalized projection and the complete native page data.
CREATE TABLE IF NOT EXISTS gig_snapshots (
    gig_id INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(gig_id, observed_at)
) WITHOUT ROWID;

-- Listing cards: what a gig shows in category and search results (price, rating, badges).
CREATE TABLE IF NOT EXISTS gig_card_snapshots (
    gig_id INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(gig_id, observed_at)
) WITHOUT ROWID;

-- A seller seen only by name (a listing card) has seller_id and data_json NULL.
CREATE TABLE IF NOT EXISTS sellers (
    username TEXT PRIMARY KEY,
    seller_id INTEGER,
    url TEXT NOT NULL,
    data_json TEXT CHECK(data_json IS NULL OR json_valid(data_json)),
    content_hash TEXT,
    first_seen_at TEXT NOT NULL,
    observed_at TEXT,
    last_seen_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS sellers_id ON sellers(seller_id) WHERE seller_id IS NOT NULL;

-- Seller data from a gig page (seller block) or the seller's profile (source in data_json).
CREATE TABLE IF NOT EXISTS seller_snapshots (
    username TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(username, observed_at)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS categories (
    category_id INTEGER PRIMARY KEY CHECK(category_id > 0),
    parent_id INTEGER,
    level TEXT NOT NULL,  -- categoryId, subCategoryId or nestedSubCategoryId
    name TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

-- Reviews from gig pages and from every page of the seller reviews API (kinds/reviews.py).
CREATE TABLE IF NOT EXISTS reviews (
    review_id TEXT PRIMARY KEY,
    gig_id INTEGER NOT NULL,
    author TEXT,
    rating REAL,
    created_at TEXT,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    content_hash TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS reviews_gig ON reviews(gig_id);

CREATE TABLE IF NOT EXISTS review_snapshots (
    review_id TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(review_id, observed_at)
) WITHOUT ROWID;

-- Media URLs referenced by a gig page or a portfolio; downloaded files are not tracked here.
CREATE TABLE IF NOT EXISTS media (
    owner_kind TEXT NOT NULL,  -- gig or portfolio_project
    owner_key TEXT NOT NULL,
    url TEXT NOT NULL,
    scope TEXT,
    source_path TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(owner_kind, owner_key, url)
) WITHOUT ROWID;

-- One listing = one category or search with its filters and sort, without the page number.
CREATE TABLE IF NOT EXISTS listings (
    listing_url TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    filters_json TEXT NOT NULL CHECK(json_valid(filters_json)),
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS listing_pages (
    listing_url TEXT NOT NULL,
    page INTEGER NOT NULL CHECK(page > 0),
    observed_at TEXT NOT NULL,
    cards INTEGER NOT NULL,
    reported_total INTEGER,
    has_more INTEGER NOT NULL,
    PRIMARY KEY(listing_url, page, observed_at)
) WITHOUT ROWID;

-- rank = position counted across pages when the page size is known, otherwise NULL.
CREATE TABLE IF NOT EXISTS listing_positions (
    listing_url TEXT NOT NULL,
    page INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    position INTEGER NOT NULL CHECK(position > 0),
    rank INTEGER,
    gig_id INTEGER NOT NULL,
    PRIMARY KEY(listing_url, page, observed_at, position)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS listing_positions_gig ON listing_positions(gig_id, observed_at);

CREATE TABLE IF NOT EXISTS portfolio_projects (
    project_id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    content_hash TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS portfolio_projects_seller ON portfolio_projects(username);

CREATE TABLE IF NOT EXISTS portfolio_project_snapshots (
    project_id TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(project_id, observed_at)
) WITHOUT ROWID;

-- The seller's portfolio index: how many projects Fiverr reports and which were listed.
CREATE TABLE IF NOT EXISTS portfolio_snapshots (
    username TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    data_json TEXT NOT NULL CHECK(json_valid(data_json)),
    last_seen_at TEXT NOT NULL,
    PRIMARY KEY(username, observed_at)
) WITHOUT ROWID;

-- Which archived pages (queue.sqlite responses) are already in this database, and how they
-- went: saved, failed (with the parse error) or skipped (no known kind). A collector projects
-- only pages not listed here; a replay with --again processes every page once more.
CREATE TABLE IF NOT EXISTS archive_pages (
    archive TEXT NOT NULL,
    task_id INTEGER NOT NULL,
    observed_at TEXT NOT NULL,
    kind TEXT,
    outcome TEXT NOT NULL CHECK(outcome IN ('saved','failed','skipped')),
    error TEXT,
    PRIMARY KEY(archive, task_id)
) WITHOUT ROWID;

-- The collector's queue (fiverr/collect.py): every page URL once. status pending waits for
-- ready_at; done is fetched again once ready_at (its refresh time) has passed; failed (404,
-- 410) is never fetched again; running is reset to pending when a collector starts.
CREATE TABLE IF NOT EXISTS queue (
    url TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','running','done','failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    ready_at REAL NOT NULL,
    error TEXT,
    added_at TEXT NOT NULL,
    done_at TEXT
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS queue_ready ON queue(kind, ready_at)
    WHERE status IN ('pending','done');
