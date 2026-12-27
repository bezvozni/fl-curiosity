-- Upwork result database (upwork.sqlite). Layout: storage/records.py; meaning of every column below.
-- Money is integer cents in currency (USD on Upwork); times are ISO 8601 UTC text.
-- NULL means the page did not say; 0 is a real zero. Read the *_current views for the
-- latest state: one row per job.

CREATE TABLE IF NOT EXISTS category (
    category_slug TEXT PRIMARY KEY,        -- e.g. 'ai-apps-integration'
    name TEXT,                             -- 'AI Apps & Integration'
    group_slug TEXT,                       -- the category group, e.g. 'web-mobile-software-dev'
    group_name TEXT                        -- 'Web, Mobile & Software Dev'
);

CREATE TABLE IF NOT EXISTS skill (
    skill_uid TEXT PRIMARY KEY,            -- Upwork ontology uid
    name TEXT
);

CREATE TABLE IF NOT EXISTS job (
    job_id TEXT PRIMARY KEY,               -- '~02...' from the job URL (ciphertext)
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES job_version(version_id)
);

CREATE TABLE IF NOT EXISTS job_version (
    version_id INTEGER PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES job(job_id),
    observed_at TEXT NOT NULL,             -- when this version was first read
    last_seen_at TEXT NOT NULL,            -- last read with the same content
    content_hash TEXT NOT NULL,
    availability TEXT NOT NULL CHECK(availability IN ('available','no_longer_available','private')),
    url TEXT NOT NULL,
    job_uid INTEGER,                       -- Upwork numeric job uid
    title TEXT,
    description TEXT,
    posted_at TEXT,                        -- job.postedOn / JSON-LD datePosted
    published_at TEXT,                     -- job.publishTime
    renewed INTEGER,                       -- 1 when the client renewed (bumped) the job
    contract_type TEXT CHECK(contract_type IN ('fixed','hourly')),
    budget_cents INTEGER,                  -- fixed price
    hourly_min_cents INTEGER,
    hourly_max_cents INTEGER,
    currency TEXT,                         -- 'USD'
    duration_label TEXT,                   -- '1 to 3 months'
    duration_weeks INTEGER,
    workload TEXT,                         -- 'Less than 30 hrs/week' ...
    experience_level TEXT CHECK(experience_level IN ('entry','intermediate','expert')),
    positions_to_hire INTEGER,
    contract_to_hire INTEGER,              -- 1/0
    category_slug TEXT REFERENCES category(category_slug),
    occupation TEXT,                       -- the job's specialty (sands.occupation.prefLabel)
    proposals INTEGER,                     -- clientActivity.totalApplicants
    proposals_range TEXT,                  -- the visible tier, e.g. '20 to 50'
    interviewing INTEGER,
    invites_sent INTEGER,
    unanswered_invites INTEGER,
    hired INTEGER,
    client_last_active_at TEXT,
    client_country TEXT,                   -- as Upwork writes it: 'United States' or 'USA'
    client_country_code TEXT,              -- ISO 3166 alpha-2 of client_country, e.g. 'US'
    client_city TEXT,
    client_timezone TEXT,
    client_payment_verified INTEGER,
    client_phone_verified INTEGER,
    client_spent_cents INTEGER,            -- total spent on Upwork
    client_rating REAL,                    -- 0..5
    client_reviews INTEGER,
    client_hires INTEGER,                  -- jobs with hires
    client_active_hires INTEGER,
    client_member_since TEXT,              -- company contract date
    client_company_size INTEGER,
    client_industry TEXT,
    client_is_enterprise INTEGER,
    client_is_top INTEGER,
    min_job_success_score INTEGER,         -- required JSS, 0 = none
    min_hours INTEGER,                     -- required Upwork hours, 0 = none
    min_hours_week INTEGER,                -- hours a week the job needs (minHoursWeek)
    english_level INTEGER,                 -- required English level, 0 = any
    rising_talent INTEGER,
    portfolio_required INTEGER,
    local_market INTEGER,                  -- 1: the client prefers freelancers near them
    location_check_required INTEGER,
    deadline TEXT,                         -- job.deadline when the client set one
    hiring_now INTEGER,                    -- job.hiringNow
    job_status INTEGER,                    -- job.status as the site numbers it (1 seen: open)
    client_hours REAL,                     -- hours billed by the client's freelancers
    client_assignments INTEGER,            -- contracts the client ever made
    client_utc_offset_minutes INTEGER      -- the client's time zone offset, e.g. -180
);
-- No client id: the job page a visitor gets (auth.isVisitor) leaves buyer.company.companyId,
-- teamUid, workHistory and openJobs empty (real pages, 07.12.2026, issue #141); the client
-- columns above are what that page shows about the client when the job is read.

CREATE INDEX IF NOT EXISTS job_version_job ON job_version(job_id, observed_at);
CREATE INDEX IF NOT EXISTS job_version_published ON job_version(published_at);
CREATE INDEX IF NOT EXISTS job_version_category ON job_version(category_slug);

CREATE TABLE IF NOT EXISTS job_skill (
    version_id INTEGER NOT NULL REFERENCES job_version(version_id),
    position INTEGER NOT NULL,             -- order on the page, from 1
    skill_uid TEXT NOT NULL REFERENCES skill(skill_uid),
    relevance TEXT,                        -- 'MANDATORY' ...
    PRIMARY KEY(version_id, position)
);

CREATE INDEX IF NOT EXISTS job_skill_skill ON job_skill(skill_uid);

CREATE TABLE IF NOT EXISTS job_segment (
    version_id INTEGER NOT NULL REFERENCES job_version(version_id),
    position INTEGER NOT NULL,             -- order on the page, from 1
    name TEXT,                             -- 'Employment'
    label TEXT,                            -- 'One-time project'
    type TEXT,                             -- 'EMPLOYMENT'
    value TEXT,                            -- 'EMPLOYMENT_PROJECT'
    PRIMARY KEY(version_id, position)
);

CREATE TABLE IF NOT EXISTS job_tool (
    version_id INTEGER NOT NULL REFERENCES job_version(version_id),
    position INTEGER NOT NULL,
    name TEXT NOT NULL,                    -- a tool the job names (job.tools)
    PRIMARY KEY(version_id, position)
);

CREATE TABLE IF NOT EXISTS job_question (
    version_id INTEGER NOT NULL REFERENCES job_version(version_id),
    position INTEGER NOT NULL,             -- one line of the visible block, from 1
    question TEXT NOT NULL,                -- a screening question a proposal must answer
    PRIMARY KEY(version_id, position)
);

CREATE TABLE IF NOT EXISTS job_qualification (
    version_id INTEGER NOT NULL REFERENCES job_version(version_id),
    position INTEGER NOT NULL,             -- one line of 'Preferred qualifications', from 1
    text TEXT NOT NULL,                    -- e.g. 'Job Success Score: At least 90%'
    PRIMARY KEY(version_id, position)
);

CREATE TABLE IF NOT EXISTS job_allowed_country (
    version_id INTEGER NOT NULL REFERENCES job_version(version_id),
    country TEXT NOT NULL,                 -- applicants must be in one of these countries;
                                           -- no rows: open to every country
    PRIMARY KEY(version_id, country)
);

CREATE TABLE IF NOT EXISTS job_requirement (
    version_id INTEGER NOT NULL REFERENCES job_version(version_id),
    position INTEGER NOT NULL,             -- from 1, over all kinds
    kind TEXT NOT NULL,                    -- which preference of the client: 'country', 'region',
                                           -- 'state', 'timezone', 'language', 'location',
                                           -- 'location_note', 'location_flexibility'
    value TEXT NOT NULL,                   -- as the page's data writes it
    PRIMARY KEY(version_id, position)
);

CREATE TABLE IF NOT EXISTS job_deliverable (
    version_id INTEGER NOT NULL REFERENCES job_version(version_id),
    position INTEGER NOT NULL,             -- one line of job.deliverables, from 1
    text TEXT NOT NULL,                    -- a result the client expects
    PRIMARY KEY(version_id, position)
);

-- Jobs a job page shows under 'Explore similar jobs' (up to 4), often months old. Their own pages
-- are not read for it; similar_job_id is in job only when a search showed that job too.
CREATE TABLE IF NOT EXISTS similar_job (
    similar_job_id TEXT PRIMARY KEY,       -- '~02...', as job.job_id
    title TEXT,
    description TEXT,
    contract_type TEXT CHECK(contract_type IN ('fixed','hourly')),
    budget_cents INTEGER,                  -- fixed price
    hourly_min_cents INTEGER,
    hourly_max_cents INTEGER,
    experience_level TEXT,
    duration_label TEXT,
    workload TEXT,                         -- 'Less than 30 hrs/week' ...
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS job_similar (
    job_id TEXT NOT NULL REFERENCES job(job_id),
    similar_job_id TEXT NOT NULL REFERENCES similar_job(similar_job_id),
    position INTEGER NOT NULL,             -- order on the page, from 1
    PRIMARY KEY(job_id, similar_job_id)
);

CREATE TABLE IF NOT EXISTS job_card (
    job_id TEXT PRIMARY KEY REFERENCES job(job_id),  -- the job's first card in search results
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    search_url TEXT,                       -- the search where the job appeared first
    page INTEGER,
    position INTEGER,                      -- position on that page, from 1
    title TEXT,
    published_at TEXT,
    contract_type TEXT CHECK(contract_type IN ('fixed','hourly')),
    budget_cents INTEGER,
    hourly_min_cents INTEGER,
    hourly_max_cents INTEGER,
    duration_label TEXT,
    experience_level TEXT,
    client_payment_verified INTEGER,
    client_reviews INTEGER,
    premium INTEGER
);

-- What a search says of a job itself. It costs no request of its own and is the only source for
-- a private listing (about every eighth job): its page shows a visitor nothing. Written once,
-- the first time a search shows the job after this table appeared (issue #40).
CREATE TABLE IF NOT EXISTS job_brief (
    job_id TEXT PRIMARY KEY REFERENCES job(job_id),
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    description TEXT,                      -- the whole text, not a cut one
    created_at TEXT,                       -- when the client began it; published_at is in job_card
    workload TEXT                          -- 'part_time', 'full_time', 'not_sure'; NULL: fixed price
);

CREATE TABLE IF NOT EXISTS job_brief_skill (
    job_id TEXT NOT NULL REFERENCES job(job_id),
    skill_uid TEXT NOT NULL REFERENCES skill(skill_uid),
    position INTEGER NOT NULL,             -- order on the card, from 1
    PRIMARY KEY(job_id, skill_uid)
);

CREATE INDEX IF NOT EXISTS job_brief_skill_skill ON job_brief_skill(skill_uid);

-- How a job ended: its first reading beside its last one, a week after publication (ADR-0022).
-- A job closed by then is 'no_longer_available' and its page no longer shows proposals or hires.
CREATE VIEW IF NOT EXISTS job_outcome AS
SELECT
    f.job_id, f.title, f.published_at, f.contract_type, f.budget_cents, f.category_slug,
    f.observed_at AS first_read_at, f.proposals AS first_proposals, f.hired AS first_hired,
    l.observed_at AS last_read_at, l.availability AS last_availability,
    l.proposals AS last_proposals, l.interviewing AS last_interviewing, l.hired AS last_hired
FROM job AS j
JOIN job_version AS l ON l.version_id = j.current_version_id
JOIN job_version AS f ON f.version_id = (
    SELECT version_id FROM job_version
    WHERE job_id = j.job_id AND availability = 'available'
    ORDER BY observed_at LIMIT 1
)
WHERE l.version_id <> f.version_id;
