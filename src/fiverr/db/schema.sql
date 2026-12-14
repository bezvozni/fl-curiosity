-- Fiverr result database (fiverr.sqlite). Layout: storage/records.py; meaning of every column below.
-- Money is integer cents in the page's currency (Fiverr pages are read in USD); times are
-- ISO 8601 UTC text. NULL means the page did not say; 0 is a real zero. Read the *_current
-- views for the latest state: one row per gig, seller, review, project, listing page.

-- Lookups.

-- Fiverr numbers its three category levels separately: category 10 (Programming & Tech) and
-- subcategory 10 (Mixing & Mastering) are different things, so each level has its own table.
CREATE TABLE IF NOT EXISTS category (
    category_id INTEGER PRIMARY KEY,       -- Fiverr categoryId
    name TEXT                              -- 'Video & Animation'
);

CREATE TABLE IF NOT EXISTS subcategory (
    subcategory_id INTEGER PRIMARY KEY,    -- Fiverr subCategoryId
    name TEXT,                             -- 'Video Editing'
    category_id INTEGER REFERENCES category(category_id)
);

CREATE TABLE IF NOT EXISTS nested_subcategory (
    nested_subcategory_id INTEGER PRIMARY KEY,  -- Fiverr nestedSubCategoryId
    name TEXT,
    subcategory_id INTEGER REFERENCES subcategory(subcategory_id)
);

CREATE TABLE IF NOT EXISTS skill (
    skill_id TEXT PRIMARY KEY,             -- Fiverr structured skill id
    name TEXT
);

CREATE TABLE IF NOT EXISTS tag (
    tag_slug TEXT PRIMARY KEY,             -- 'video-editor'
    name TEXT                              -- 'video editor'
);

CREATE TABLE IF NOT EXISTS industry (
    industry_id TEXT PRIMARY KEY,
    name TEXT
);

-- Sellers.

CREATE TABLE IF NOT EXISTS seller (
    username TEXT PRIMARY KEY,             -- fiverr.com/<username>
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES seller_version(version_id)
);

CREATE TABLE IF NOT EXISTS seller_version (
    version_id INTEGER PRIMARY KEY,
    username TEXT NOT NULL REFERENCES seller(username),
    observed_at TEXT NOT NULL,             -- when this version was first read
    last_seen_at TEXT NOT NULL,            -- last read with the same content
    content_hash TEXT NOT NULL,
    seller_id INTEGER,                     -- Fiverr numeric user id
    display_name TEXT,
    one_liner TEXT,                        -- the headline under the name
    description TEXT,
    country_code TEXT,                     -- ISO 3166 alpha-2
    country TEXT,
    timezone TEXT,                         -- 'Europe/Bucharest'
    joined_at TEXT,                        -- member since
    level TEXT,                            -- 'NEW_SELLER', 'LEVEL_ONE', 'LEVEL_TWO', 'TOP_RATED' ...
    is_pro INTEGER,                        -- 1/0
    is_verified INTEGER,
    is_active INTEGER,
    is_highly_responsive INTEGER,
    is_on_vacation INTEGER,
    is_agency INTEGER,
    response_time_hours INTEGER,
    rating REAL,                           -- 0..5 over all the seller's reviews
    ratings_count INTEGER,
    hourly_rate_cents INTEGER,
    approved_gigs INTEGER,                 -- active gigs the profile declares
    completed_orders INTEGER,
    portfolio_projects INTEGER,
    profile_image_url TEXT,
    intro_video_url TEXT
);

CREATE INDEX IF NOT EXISTS seller_version_seller ON seller_version(username, observed_at);

CREATE TABLE IF NOT EXISTS seller_language (
    version_id INTEGER NOT NULL REFERENCES seller_version(version_id),
    language_code TEXT NOT NULL,           -- 'EN'
    level TEXT,                            -- 'NATIVE_OR_BILINGUAL', 'FLUENT', 'CONVERSATIONAL', 'BASIC'
    PRIMARY KEY(version_id, language_code)
);

CREATE TABLE IF NOT EXISTS seller_skill (
    version_id INTEGER NOT NULL REFERENCES seller_version(version_id),
    position INTEGER NOT NULL,             -- order on the profile, from 1
    skill_id TEXT NOT NULL REFERENCES skill(skill_id),
    level TEXT,                            -- 'BEGINNER', 'INTERMEDIATE', 'PRO'
    verified INTEGER,
    PRIMARY KEY(version_id, position)
);

CREATE TABLE IF NOT EXISTS seller_certification (
    version_id INTEGER NOT NULL REFERENCES seller_version(version_id),
    position INTEGER NOT NULL,
    name TEXT,
    issuer TEXT,
    year INTEGER,
    PRIMARY KEY(version_id, position)
);

CREATE TABLE IF NOT EXISTS seller_education (
    version_id INTEGER NOT NULL REFERENCES seller_version(version_id),
    position INTEGER NOT NULL,
    school TEXT,
    degree TEXT,                           -- field of study
    degree_title TEXT,                     -- 'MA', 'CERTIFICATE' ...
    country_code TEXT,
    to_year INTEGER,
    PRIMARY KEY(version_id, position)
);

CREATE TABLE IF NOT EXISTS seller_work_experience (
    version_id INTEGER NOT NULL REFERENCES seller_version(version_id),
    position INTEGER NOT NULL,
    company TEXT,
    title TEXT,
    employment_type TEXT,                  -- 'FULL_TIME' ...
    started_at TEXT,
    ended_at TEXT,
    is_current INTEGER,
    description TEXT,
    PRIMARY KEY(version_id, position)
);

CREATE TABLE IF NOT EXISTS seller_gig (
    version_id INTEGER NOT NULL REFERENCES seller_version(version_id),
    position INTEGER NOT NULL,             -- the gigs the profile lists, in its order
    gig_id INTEGER NOT NULL REFERENCES gig(gig_id),
    PRIMARY KEY(version_id, position)
);

-- Gigs.

CREATE TABLE IF NOT EXISTS gig (
    gig_id INTEGER PRIMARY KEY,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES gig_version(version_id)
);

CREATE TABLE IF NOT EXISTS gig_version (
    version_id INTEGER PRIMARY KEY,
    gig_id INTEGER NOT NULL REFERENCES gig(gig_id),
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    seller_username TEXT REFERENCES seller(username),
    url TEXT NOT NULL,
    status TEXT,                           -- 'approved' ...
    title TEXT,
    description TEXT,                      -- text without HTML
    category_id INTEGER REFERENCES category(category_id),
    subcategory_id INTEGER REFERENCES subcategory(subcategory_id),
    nested_subcategory_id INTEGER REFERENCES nested_subcategory(nested_subcategory_id),
    rating REAL,                           -- 0..5 over the gig's reviews
    ratings_count INTEGER,
    rating_communication REAL,
    rating_quality REAL,                   -- quality of delivery
    rating_value REAL,                     -- value for money
    reviews_count INTEGER,                 -- reviews the gig page reports
    favorites INTEGER,                     -- buyers who saved the gig
    orders_in_queue INTEGER,
    is_pro INTEGER,
    currency TEXT,                         -- of the package prices: 'USD' (not the visitor's)
    min_price_cents INTEGER,               -- cheapest package
    ai_summary TEXT                        -- Fiverr's own summary of the reviews
);

CREATE INDEX IF NOT EXISTS gig_version_gig ON gig_version(gig_id, observed_at);
CREATE INDEX IF NOT EXISTS gig_version_seller ON gig_version(seller_username);
CREATE INDEX IF NOT EXISTS gig_version_subcategory ON gig_version(subcategory_id);

CREATE TABLE IF NOT EXISTS gig_package (
    version_id INTEGER NOT NULL REFERENCES gig_version(version_id),
    package_no INTEGER NOT NULL,           -- 1 basic, 2 standard, 3 premium
    title TEXT,
    description TEXT,
    price_cents INTEGER,
    delivery_hours INTEGER,
    revisions INTEGER,                     -- NULL: not stated; -1: unlimited
    extra_fast_price_cents INTEGER,
    extra_fast_hours INTEGER,
    PRIMARY KEY(version_id, package_no)
);

CREATE TABLE IF NOT EXISTS gig_package_feature (
    version_id INTEGER NOT NULL REFERENCES gig_version(version_id),
    package_no INTEGER NOT NULL,
    position INTEGER NOT NULL,
    name TEXT,                             -- 'footage_length'
    label TEXT,                            -- 'Footage provided by buyer (minutes)'
    type TEXT,                             -- 'NUMERIC', 'BOOLEAN'
    included INTEGER,                      -- 1: in the package; 0: an extra for a price
    value INTEGER,
    extra_price_cents INTEGER,
    extra_hours INTEGER,
    PRIMARY KEY(version_id, package_no, position)
);

CREATE TABLE IF NOT EXISTS gig_tag (
    version_id INTEGER NOT NULL REFERENCES gig_version(version_id),
    position INTEGER NOT NULL,
    tag_slug TEXT NOT NULL REFERENCES tag(tag_slug),
    PRIMARY KEY(version_id, position)
);

CREATE INDEX IF NOT EXISTS gig_tag_tag ON gig_tag(tag_slug);

CREATE TABLE IF NOT EXISTS gig_faq (
    version_id INTEGER NOT NULL REFERENCES gig_version(version_id),
    position INTEGER NOT NULL,
    question TEXT,
    answer TEXT,
    PRIMARY KEY(version_id, position)
);

CREATE TABLE IF NOT EXISTS gig_attribute (
    version_id INTEGER NOT NULL REFERENCES gig_version(version_id),
    name TEXT NOT NULL,                    -- 'service_type'
    value TEXT NOT NULL,                   -- 'shorts_reels'
    label TEXT,                            -- 'Shorts & reels'
    PRIMARY KEY(version_id, name, value)
);

CREATE TABLE IF NOT EXISTS gig_media (
    version_id INTEGER NOT NULL REFERENCES gig_version(version_id),
    position INTEGER NOT NULL,
    scope TEXT,                            -- 'gig_gallery', 'delivered_work', 'seller_intro_video'
    url TEXT NOT NULL,                     -- join files.url for the downloaded file
    PRIMARY KEY(version_id, position)
);

-- Reviews.

CREATE TABLE IF NOT EXISTS review (
    review_id TEXT PRIMARY KEY,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES review_version(version_id)
);

CREATE TABLE IF NOT EXISTS review_version (
    version_id INTEGER PRIMARY KEY,
    review_id TEXT NOT NULL REFERENCES review(review_id),
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    gig_id INTEGER REFERENCES gig(gig_id),
    reviewer TEXT,                         -- buyer username
    reviewer_country_code TEXT,
    reviewer_country TEXT,
    rating REAL,                           -- 1..5
    comment TEXT,
    comment_language TEXT,
    created_at TEXT,
    order_price_range TEXT,                -- as shown: 'Up to $50', '$100-$200'
    order_price_max_cents INTEGER,         -- upper end of that range in USD
    order_days INTEGER,                    -- how long the order took
    repeat_buyer INTEGER,
    business_buyer INTEGER,
    cancelled_order INTEGER,
    has_work_sample INTEGER,
    seller_response TEXT,
    seller_response_at TEXT
);

CREATE INDEX IF NOT EXISTS review_version_gig ON review_version(gig_id);

-- Categories by seller country and language (kinds/category.py).

CREATE TABLE IF NOT EXISTS category_page (
    path TEXT PRIMARY KEY,                 -- '/categories/video-animation/video-editing'
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES category_page_version(version_id)
);

CREATE TABLE IF NOT EXISTS category_page_version (
    version_id INTEGER PRIMARY KEY,
    path TEXT NOT NULL REFERENCES category_page(path),
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    gigs_total INTEGER,                    -- gigs of the category without filters
    facets_known INTEGER                   -- 0: the page had no counts by country or language
);

CREATE TABLE IF NOT EXISTS category_page_facet (
    version_id INTEGER NOT NULL REFERENCES category_page_version(version_id),
    facet TEXT NOT NULL,                   -- 'seller_location' or 'seller_language'
    value TEXT NOT NULL,                   -- 'UA'; a language as the site writes it ('ru', 'RU')
    gigs INTEGER NOT NULL,                 -- gigs of the category from such sellers
    PRIMARY KEY(version_id, facet, value)
);

-- Portfolio.

CREATE TABLE IF NOT EXISTS seller_portfolio (
    username TEXT PRIMARY KEY REFERENCES seller(username),
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,            -- last read of the seller's portfolio API
    has_portfolio INTEGER,                 -- 0: the API answered 404, the seller has none
    projects INTEGER                       -- projects the portfolio reports; 0 without one
);

CREATE TABLE IF NOT EXISTS portfolio_project (
    project_id TEXT PRIMARY KEY,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES portfolio_project_version(version_id)
);

CREATE TABLE IF NOT EXISTS portfolio_project_version (
    version_id INTEGER PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES portfolio_project(project_id),
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    seller_username TEXT REFERENCES seller(username),
    title TEXT,
    description TEXT,
    source TEXT,                           -- 'EXTERNAL' (outside Fiverr) or a Fiverr order
    price_cents INTEGER,
    duration TEXT,                         -- 'ONE_TO_SEVEN_DAYS' ...
    started_at TEXT,
    subcategory_id INTEGER REFERENCES subcategory(subcategory_id),
    items INTEGER                          -- media items the project reports
);

CREATE INDEX IF NOT EXISTS portfolio_project_version_seller
    ON portfolio_project_version(seller_username);

CREATE TABLE IF NOT EXISTS portfolio_item (
    version_id INTEGER NOT NULL REFERENCES portfolio_project_version(version_id),
    position INTEGER NOT NULL,
    item_id TEXT,
    content_type TEXT,
    preview_url TEXT,
    media_url TEXT,                        -- join files.url for the downloaded file
    width INTEGER,
    height INTEGER,
    PRIMARY KEY(version_id, position)
);

CREATE TABLE IF NOT EXISTS portfolio_industry (
    version_id INTEGER NOT NULL REFERENCES portfolio_project_version(version_id),
    industry_id TEXT NOT NULL REFERENCES industry(industry_id),
    PRIMARY KEY(version_id, industry_id)
);

-- Listings: one page of a category or search with its filters and sort.

CREATE TABLE IF NOT EXISTS listing_page (
    page_url TEXT PRIMARY KEY,             -- listing URL (filters sorted, no tracking) + page
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES listing_page_version(version_id)
);

CREATE TABLE IF NOT EXISTS listing_page_version (
    version_id INTEGER PRIMARY KEY,
    page_url TEXT NOT NULL REFERENCES listing_page(page_url),
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    listing_url TEXT NOT NULL,             -- the listing without the page number
    path TEXT,                             -- '/categories/video-animation/video-editing'
    filters TEXT,                          -- the query, e.g. 'filter=rating&ref=seller_level:top_rated_seller'
    page INTEGER NOT NULL,
    page_size INTEGER,
    reported_total INTEGER,                -- the site's own result count
    has_more INTEGER
);

CREATE TABLE IF NOT EXISTS listing_page_gig (
    version_id INTEGER NOT NULL REFERENCES listing_page_version(version_id),
    position INTEGER NOT NULL,             -- rank on the page, from 1
    gig_id INTEGER NOT NULL REFERENCES gig(gig_id),
    seller_username TEXT REFERENCES seller(username),
    PRIMARY KEY(version_id, position)
);

CREATE INDEX IF NOT EXISTS listing_page_gig_gig ON listing_page_gig(gig_id);

-- Media by URL: files.url and file_location.url join here (collector.offload, db/places.py).
CREATE INDEX IF NOT EXISTS gig_media_url ON gig_media(url);
CREATE INDEX IF NOT EXISTS portfolio_item_media_url ON portfolio_item(media_url);
CREATE INDEX IF NOT EXISTS portfolio_item_preview_url ON portfolio_item(preview_url);
