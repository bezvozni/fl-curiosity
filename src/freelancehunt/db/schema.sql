-- Freelancehunt result database (freelancehunt.sqlite). Layout: storage/records.py; meaning of every
-- column below. Money is integer cents (kopiykas, groszy ...) with its ISO currency code;
-- times are ISO 8601 UTC text, dates YYYY-MM-DD. NULL means the page did not say; 0 is a real
-- zero. Read the *_current views for the latest state: one row per id.
--
-- Where the facts come from: the projects feed of the public API (api.freelancehunt.com/v2/
-- projects) gives project, project_feed and employer_feed; the project page gives project_page, bid and project_attachment;
-- profile pages give employer and freelancer; the reviews endpoint of a profile gives review;
-- a portfolio work page gives work. Relative times of the site ("visited 3 hours ago") are not
-- kept: they change on every read and are not facts.

CREATE TABLE IF NOT EXISTS skill (
    skill_id INTEGER PRIMARY KEY,          -- Freelancehunt skill id (the API's skills[].id)
    name TEXT                              -- 'Веб-программирование'
);

CREATE TABLE IF NOT EXISTS tag (
    tag_id INTEGER PRIMARY KEY,            -- the API's tags[].id
    name TEXT
);

CREATE TABLE IF NOT EXISTS project_status (
    status_id INTEGER PRIMARY KEY,         -- 11 accepting bids, 13 terms, 12 reserve, 14 work, 21 done ...
    name TEXT                              -- 'Прием ставок'
);

-- Profiles --------------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS employer (
    login TEXT PRIMARY KEY,                -- from /employer/<login>.html
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES employer_version(version_id)
);

CREATE TABLE IF NOT EXISTS employer_version (
    version_id INTEGER PRIMARY KEY,
    login TEXT NOT NULL REFERENCES employer(login),
    observed_at TEXT NOT NULL,             -- when this version was first read
    last_seen_at TEXT NOT NULL,            -- last read with the same content
    content_hash TEXT NOT NULL,
    profile_id INTEGER,                    -- numeric profile id (reviews endpoint)
    name TEXT,
    location TEXT,                         -- 'Киев, Украина'
    company TEXT,                          -- the company the employer links
    company_url TEXT,
    is_verified INTEGER,                   -- 1 when the site shows its verified badge
    has_plus INTEGER,                      -- 1 with an active Plus subscription
    projects INTEGER,                      -- the 'Projects' cell of the profile card
    average_grade REAL,                    -- 'Grade' cell, 1..5; NULL when the site shows '-'
    rating INTEGER,                        -- 'Rating' cell: Freelancehunt rating points
    projects_completed INTEGER,            -- 'Projects completed'
    freelancers_hired INTEGER,             -- 'Cooperation with freelancers'
    member_for TEXT,                       -- 'On the service': '7 лет'
    safe_projects INTEGER,                 -- 'Total projects' (paid through the Safe)
    arbitrations INTEGER,
    grade_payment REAL,                    -- average grades given by freelancers, 1..5
    grade_task REAL,                       -- task statement
    grade_requirements REAL,               -- clarity of requirements
    grade_contact REAL,
    reviews_count INTEGER,                 -- the Reviews tab counter
    freelancer_login TEXT REFERENCES freelancer(login)  -- the same person's freelancer profile
);

-- What the projects feed says of an employer. It needs no CAPTCHA, so it is there for every
-- project of the feed, also when the profile page (employer) was never read.
CREATE TABLE IF NOT EXISTS employer_feed (
    login TEXT PRIMARY KEY REFERENCES employer(login),
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES employer_feed_version(version_id)
);

CREATE TABLE IF NOT EXISTS employer_feed_version (
    version_id INTEGER PRIMARY KEY,
    login TEXT NOT NULL REFERENCES employer_feed(login),
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    profile_id INTEGER,                    -- the API's employer id
    rating INTEGER,                        -- Freelancehunt rating points
    average_grade REAL,                    -- out of 10, unlike employer_version (1..5)
    positive_reviews INTEGER,
    negative_reviews INTEGER,
    projects_completed INTEGER             -- the API's completed_projects
);

CREATE TABLE IF NOT EXISTS freelancer (
    login TEXT PRIMARY KEY,                -- from /freelancer/<login>.html
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES freelancer_version(version_id)
);

CREATE TABLE IF NOT EXISTS freelancer_version (
    version_id INTEGER PRIMARY KEY,
    login TEXT NOT NULL REFERENCES freelancer(login),
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    profile_id INTEGER,
    name TEXT,
    location TEXT,
    availability TEXT,                     -- the status badge: 'Свободен для работы', 'Немного занят'
    is_verified INTEGER,
    has_plus INTEGER,
    positive_reviews INTEGER,              -- thumbs up on the profile card
    negative_reviews INTEGER,
    projects INTEGER,                      -- 'Projects' cell
    average_grade REAL,                    -- 'Grade' cell, 1..5
    rating INTEGER,                        -- 'Rating' cell
    bids_two_weeks INTEGER,                -- 'Bids in the last two weeks'
    clients INTEGER,                       -- 'Cooperation with clients'
    responsiveness TEXT,                   -- 'Отвечает в течение 8 часов', 'Отвечает на 75% сообщений'
    headline TEXT,                         -- the quoted line above the resume
    resume TEXT,
    safe_projects INTEGER,                 -- 'Total projects'
    success_rate INTEGER,                  -- 'Successful projects', percent
    arbitrations INTEGER,
    grade_professionalism REAL,            -- average grades given by clients, 1..5
    grade_quality REAL,
    grade_price REAL,
    grade_contact REAL,
    grade_schedule REAL,
    portfolio_count INTEGER,               -- the Portfolio tab counter
    reviews_count INTEGER,                 -- the Reviews tab counter
    employer_login TEXT REFERENCES employer(login)  -- the same person's employer profile
);

CREATE TABLE IF NOT EXISTS freelancer_skill (
    version_id INTEGER NOT NULL REFERENCES freelancer_version(version_id),
    position INTEGER NOT NULL,             -- order on the page, from 0
    skill_group TEXT,                      -- 'Программирование'
    skill_slug TEXT,                       -- 'veb-programmirovanie' from the skill link
    name TEXT NOT NULL,
    price_cents INTEGER,                   -- the freelancer's price for it
    currency TEXT,
    price_unit TEXT,                       -- 'hour' or 'project'
    PRIMARY KEY (version_id, position)
);

CREATE TABLE IF NOT EXISTS freelancer_specialization (
    version_id INTEGER NOT NULL REFERENCES freelancer_version(version_id),
    position INTEGER NOT NULL,
    skill_slug TEXT,
    name TEXT NOT NULL,
    rank INTEGER,                          -- place among freelancers of the skill: '513 место'
    rank_of INTEGER,                       -- '/3332'
    price_cents INTEGER,                   -- 'от 500 UAH за час'
    currency TEXT,
    price_unit TEXT,
    PRIMARY KEY (version_id, position)
);

CREATE TABLE IF NOT EXISTS freelancer_tag (
    version_id INTEGER NOT NULL REFERENCES freelancer_version(version_id),
    position INTEGER NOT NULL,
    tag TEXT NOT NULL,
    PRIMARY KEY (version_id, position)
);

CREATE TABLE IF NOT EXISTS freelancer_language (
    version_id INTEGER NOT NULL REFERENCES freelancer_version(version_id),
    position INTEGER NOT NULL,
    language TEXT NOT NULL,                -- 'English'
    level TEXT,                            -- 'Выше среднего', 'Носитель'
    PRIMARY KEY (version_id, position)
);

CREATE TABLE IF NOT EXISTS freelancer_compliment (
    version_id INTEGER NOT NULL REFERENCES freelancer_version(version_id),
    position INTEGER NOT NULL,
    compliment TEXT NOT NULL,              -- 'Настоящий эксперт'
    count INTEGER NOT NULL,                -- how many clients gave it (shown ones only)
    PRIMARY KEY (version_id, position)
);

CREATE TABLE IF NOT EXISTS freelancer_work (
    version_id INTEGER NOT NULL REFERENCES freelancer_version(version_id),
    position INTEGER NOT NULL,             -- order in the portfolio
    work_id INTEGER NOT NULL REFERENCES work(work_id),
    PRIMARY KEY (version_id, position)
);

-- Projects --------------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS project (
    project_id INTEGER PRIMARY KEY,        -- from /project/<slug>/<id>.html
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES project_version(version_id)
);

CREATE TABLE IF NOT EXISTS project_version (
    version_id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES project(project_id),
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    url TEXT NOT NULL,                     -- the project page
    title TEXT NOT NULL,
    description TEXT,                      -- plain text
    status_id INTEGER REFERENCES project_status(status_id),
    budget_cents INTEGER,                  -- NULL: no budget given (negotiable)
    currency TEXT,                         -- 'UAH', 'EUR', 'PLN', 'USD'
    safe_type TEXT,                        -- payment: 'employer', 'split', 'developer', 'person' (direct)
    is_premium INTEGER,
    is_remote_job INTEGER,                 -- 1: a remote job offer rather than a project
    is_personal INTEGER,                   -- 1: offered to one freelancer
    location TEXT,                         -- for on-site work
    employer_login TEXT REFERENCES employer(login),
    freelancer_login TEXT REFERENCES freelancer(login),  -- the chosen freelancer
    published_at TEXT,
    expires_at TEXT,                       -- when accepting bids ends
    updates_count INTEGER                  -- clarifications the employer added (project_update)
);

CREATE TABLE IF NOT EXISTS project_skill (
    version_id INTEGER NOT NULL REFERENCES project_version(version_id),
    position INTEGER NOT NULL,
    skill_id INTEGER NOT NULL REFERENCES skill(skill_id),
    PRIMARY KEY (version_id, position)
);

CREATE TABLE IF NOT EXISTS project_tag (
    version_id INTEGER NOT NULL REFERENCES project_version(version_id),
    position INTEGER NOT NULL,
    tag_id INTEGER NOT NULL REFERENCES tag(tag_id),
    PRIMARY KEY (version_id, position)
);

CREATE TABLE IF NOT EXISTS project_update (
    version_id INTEGER NOT NULL REFERENCES project_version(version_id),
    position INTEGER NOT NULL,
    published_at TEXT,
    description TEXT NOT NULL,
    PRIMARY KEY (version_id, position)
);

-- The feed's bid counter: a version per change, so the versions are the project's bids over time.
CREATE TABLE IF NOT EXISTS project_feed (
    project_id INTEGER PRIMARY KEY REFERENCES project(project_id),
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES project_feed_version(version_id)
);

CREATE TABLE IF NOT EXISTS project_feed_version (
    version_id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES project_feed(project_id),
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    bids_count INTEGER                     -- the API's bid_count
);

CREATE TABLE IF NOT EXISTS project_page (
    project_id INTEGER PRIMARY KEY REFERENCES project(project_id),
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES project_page_version(version_id)
);

CREATE TABLE IF NOT EXISTS project_page_version (
    version_id INTEGER PRIMARY KEY,
    project_id INTEGER NOT NULL REFERENCES project_page(project_id),
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    title TEXT,
    budget_cents INTEGER,                  -- the page's budget line
    currency TEXT,
    category TEXT,                         -- the category links above the title, joined by ' / '
    status_id INTEGER REFERENCES project_status(status_id),  -- the step the progress widget marks
    views INTEGER,
    bids_count INTEGER,                    -- the Bids tab counter (hidden bids included)
    bids_shown INTEGER,                    -- bids the page shows (rows of bid)
    bids_hidden_notice INTEGER,            -- 1: the page says some bids are hidden
    employer_login TEXT REFERENCES employer(login)
);

CREATE TABLE IF NOT EXISTS project_attachment (
    version_id INTEGER NOT NULL REFERENCES project_page_version(version_id),
    position INTEGER NOT NULL,
    url TEXT NOT NULL,                     -- content.freelancehunt.com; the file is in files
    name TEXT,
    PRIMARY KEY (version_id, position)
);

CREATE TABLE IF NOT EXISTS bid (
    bid_id INTEGER PRIMARY KEY,            -- the page's #bid-<id>
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES bid_version(version_id)
);

CREATE TABLE IF NOT EXISTS bid_version (
    version_id INTEGER PRIMARY KEY,
    bid_id INTEGER NOT NULL REFERENCES bid(bid_id),
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    project_id INTEGER NOT NULL REFERENCES project(project_id),
    freelancer_login TEXT REFERENCES freelancer(login),
    amount_cents INTEGER,                  -- the offered price
    currency TEXT,
    days INTEGER,                          -- the offered term
    published_at TEXT,
    comment TEXT                           -- the bid's text
);

CREATE TABLE IF NOT EXISTS bid_work (
    version_id INTEGER NOT NULL REFERENCES bid_version(version_id),
    position INTEGER NOT NULL,
    work_id INTEGER NOT NULL REFERENCES work(work_id),  -- portfolio works attached to the bid
    PRIMARY KEY (version_id, position)
);

-- Reviews and portfolio -------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS review (
    review_id INTEGER PRIMARY KEY,         -- the endpoint's reviewId
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES review_version(version_id)
);

CREATE TABLE IF NOT EXISTS review_version (
    version_id INTEGER PRIMARY KEY,
    review_id INTEGER NOT NULL REFERENCES review(review_id),
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    about TEXT NOT NULL CHECK(about IN ('employer','freelancer')),  -- whose profile it is on
    counter_review_id INTEGER,             -- the other side's review of the same project
    project_id INTEGER REFERENCES project(project_id),
    project_title TEXT,
    project_status TEXT,                   -- 'проект завершен'
    safe_type TEXT,
    budget_cents INTEGER,
    currency TEXT,
    is_contest INTEGER,
    is_personal_project INTEGER,
    is_pending INTEGER,
    employer_login TEXT REFERENCES employer(login),
    freelancer_login TEXT REFERENCES freelancer(login),
    grade INTEGER,                         -- 1..5 (10-point grades of old reviews are as given)
    comment TEXT,
    comment_language TEXT,                 -- 'uk', 'ru'
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS work (
    work_id INTEGER PRIMARY KEY,           -- from /showcase/work/<slug>/<id>.html
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    current_version_id INTEGER REFERENCES work_version(version_id)
);

CREATE TABLE IF NOT EXISTS work_version (
    version_id INTEGER PRIMARY KEY,
    work_id INTEGER NOT NULL REFERENCES work(work_id),
    observed_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    url TEXT NOT NULL,
    freelancer_login TEXT REFERENCES freelancer(login),
    title TEXT,
    description TEXT,
    category TEXT,                         -- the portfolio skill: 'Аудио и видео монтаж'
    published_on TEXT,                     -- YYYY-MM-DD
    uploaded_at TEXT,                      -- the media's upload time, when given
    views INTEGER
);

CREATE TABLE IF NOT EXISTS work_media (
    version_id INTEGER NOT NULL REFERENCES work_version(version_id),
    position INTEGER NOT NULL,
    media_type TEXT NOT NULL,              -- 'image', 'video', 'audio', 'file', 'youtube'
    url TEXT NOT NULL,                     -- the file (see files) or the YouTube page
    PRIMARY KEY (version_id, position)
);

-- Indexes for job search ------------------------------------------------------------------

CREATE INDEX IF NOT EXISTS project_version_project ON project_version(project_id, observed_at);
CREATE INDEX IF NOT EXISTS project_version_published ON project_version(published_at);
CREATE INDEX IF NOT EXISTS project_version_employer ON project_version(employer_login);
CREATE INDEX IF NOT EXISTS project_skill_skill ON project_skill(skill_id);
CREATE INDEX IF NOT EXISTS project_page_version_project ON project_page_version(project_id);
CREATE INDEX IF NOT EXISTS bid_version_project ON bid_version(project_id);
CREATE INDEX IF NOT EXISTS bid_version_freelancer ON bid_version(freelancer_login);
CREATE INDEX IF NOT EXISTS review_version_employer ON review_version(employer_login);
CREATE INDEX IF NOT EXISTS review_version_freelancer ON review_version(freelancer_login);
CREATE INDEX IF NOT EXISTS work_version_freelancer ON work_version(freelancer_login);
-- Media by URL: files.url and file_location.url join here (collector.offload, db/places.py).
CREATE INDEX IF NOT EXISTS work_media_url ON work_media(url);
CREATE INDEX IF NOT EXISTS project_attachment_url ON project_attachment(url);
