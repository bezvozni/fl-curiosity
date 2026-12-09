"""What an Upwork row must satisfy to be written (rules) and what the database should have
(checks); storage/integrity.py runs them. A rule that a page breaks rejects the page: it is kept as
an incident and retried, then given up (storage.RETRY_PAUSES); collection goes on.
"""

from collector.storage.integrity import Check, Rule

AVAILABLE = "availability <> 'available' OR "

RULES = (
    Rule("job", "id", "job_id GLOB '~[0-9]*'"),
    Rule("job_version", "url", "url = 'https://www.upwork.com/jobs/' || job_id"),
    # An open job page always has these; a private or removed one has none of them.
    Rule("job_version", "title", AVAILABLE + "title IS NOT NULL AND title <> ''"),
    Rule("job_version", "description", AVAILABLE + "description IS NOT NULL"),
    Rule("job_version", "contract_type", AVAILABLE + "contract_type IS NOT NULL"),
    Rule("job_version", "posted_at", AVAILABLE + "posted_at IS NOT NULL"),
    Rule(
        "job_version",
        "fixed_has_no_rate",
        "contract_type <> 'fixed' OR " "(hourly_min_cents IS NULL AND hourly_max_cents IS NULL)",
    ),
    Rule(
        "job_version", "hourly_has_no_budget", "contract_type <> 'hourly' OR budget_cents IS NULL"
    ),
    Rule("job_version", "rate_range", "hourly_min_cents <= hourly_max_cents"),
    Rule(
        "job_version",
        "money",
        "budget_cents > 0 AND hourly_min_cents > 0 AND hourly_max_cents > 0"
        " AND client_spent_cents >= 0",
    ),
    Rule("job_version", "client_rating", "client_rating BETWEEN 0 AND 5"),
    Rule(
        "job_version",
        "counts",
        "proposals >= 0 AND interviewing >= 0 AND invites_sent >= 0"
        " AND unanswered_invites >= 0 AND hired >= 0 AND positions_to_hire >= 0"
        " AND client_reviews >= 0 AND client_hires >= 0 AND client_active_hires >= 0",
    ),
    Rule(
        "job_version",
        "times",
        "posted_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T*'"
        " AND published_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T*'",
    ),
    Rule("job_card", "title", "title IS NOT NULL AND title <> ''"),
    Rule("job_card", "place", "page >= 1 AND position >= 1"),
    Rule("job_card", "money", "budget_cents > 0 AND hourly_min_cents > 0 AND hourly_max_cents > 0"),
    Rule("job_card", "rate_range", "hourly_min_cents <= hourly_max_cents"),
    Rule("job_skill", "position", "position >= 1"),
)

CHECKS = (
    Check(
        "job_page_not_read",
        "SELECT c.job_id, c.first_seen_at, q.status, q.attempts, q.error FROM job_card c"
        " JOIN job j ON j.job_id=c.job_id"
        " LEFT JOIN queue q ON q.url='https://www.upwork.com/jobs/' || c.job_id"
        " WHERE j.current_version_id IS NULL"
        " AND c.first_seen_at < strftime('%Y-%m-%dT%H:%M:%S', 'now', '-1 hour')"
        " ORDER BY c.first_seen_at",
        "a job a search showed over an hour ago whose job page is not in the database",
    ),
    Check(
        "job_not_queued",
        "SELECT j.job_id, j.first_seen_at FROM job j"
        " WHERE j.current_version_id IS NULL AND NOT EXISTS"
        " (SELECT 1 FROM queue q WHERE q.url='https://www.upwork.com/jobs/' || j.job_id)",
        "a job known by id whose page is not even queued: it will never be read",
    ),
    Check(
        "job_open_without_skills",
        "SELECT v.job_id, v.version_id FROM job_current v WHERE v.availability='available'"
        " AND NOT EXISTS (SELECT 1 FROM job_skill s WHERE s.version_id=v.version_id)",
        "an open job with no skills: Upwork jobs name skills, the parser may have lost them",
    ),
)
