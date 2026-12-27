"""What a Freelancehunt row must satisfy to be written (rules) and what the database should
have (checks); storage/integrity.py runs them. A rule that a page breaks rejects the page: it is kept
as an incident and retried, then given up (storage.RETRY_PAUSES); collection goes on.
"""

from collector.storage.integrity import Check, Rule

GRADE = "BETWEEN 1 AND 5"

RULES = (
    Rule("project_version", "title", "title <> ''"),
    Rule(
        "project_version",
        "budget",
        "budget_cents > 0 AND currency IS NOT NULL" " OR budget_cents IS NULL",
    ),
    Rule("project_page_version", "counts", "bids_count >= 0 AND bids_shown >= 0 AND views >= 0"),
    Rule("project_feed_version", "counts", "bids_count >= 0"),
    # The API grades out of 10, the profile page out of 5.
    Rule("employer_feed_version", "grade", "average_grade BETWEEN 0 AND 10"),
    Rule(
        "employer_feed_version",
        "counts",
        "positive_reviews >= 0 AND negative_reviews >= 0 AND projects_completed >= 0",
    ),
    Rule("bid_version", "amount", "amount_cents >= 0"),
    # Old reviews keep their 10-point grade as given (schema.sql).
    Rule("review_version", "grade", "grade BETWEEN 1 AND 10"),
    Rule("review_version", "sides", "employer_login IS NOT NULL OR freelancer_login IS NOT NULL"),
    Rule(
        "freelancer_version",
        "grades",
        f"average_grade {GRADE}"
        f" AND grade_professionalism {GRADE} AND grade_quality {GRADE} AND grade_price {GRADE}"
        f" AND grade_contact {GRADE} AND grade_schedule {GRADE}",
    ),
    Rule(
        "freelancer_version",
        "counts",
        "projects >= 0 AND clients >= 0 AND safe_projects >= 0"
        " AND arbitrations >= 0 AND portfolio_count >= 0 AND reviews_count >= 0"
        " AND success_rate BETWEEN 0 AND 100",
    ),
    Rule(
        "employer_version",
        "grades",
        f"average_grade {GRADE} AND grade_payment {GRADE}"
        f" AND grade_task {GRADE} AND grade_requirements {GRADE} AND grade_contact {GRADE}",
    ),
    Rule(
        "employer_version",
        "counts",
        "projects >= 0 AND safe_projects >= 0" " AND arbitrations >= 0 AND reviews_count >= 0",
    ),
)

CHECKS = (
    Check(
        "freelancer_reviews_missing",
        "SELECT f.login, f.reviews_count AS reported, count(r.review_id) AS collected"
        " FROM freelancer_current f LEFT JOIN review_current r"
        " ON r.about='freelancer' AND r.freelancer_login=f.login"
        " WHERE f.version_id IS NOT NULL GROUP BY f.login HAVING count(r.review_id) < f.reviews_count",
        "a freelancer with fewer reviews in the database than the Reviews tab counts",
    ),
    Check(
        "employer_reviews_missing",
        "SELECT e.login, e.reviews_count AS reported, count(r.review_id) AS collected"
        " FROM employer_current e LEFT JOIN review_current r"
        " ON r.about='employer' AND r.employer_login=e.login"
        " WHERE e.version_id IS NOT NULL GROUP BY e.login HAVING count(r.review_id) < e.reviews_count",
        "an employer with fewer reviews in the database than the Reviews tab counts",
    ),
    Check(
        "freelancer_works_missing",
        "SELECT f.login, f.portfolio_count AS reported, count(w.work_id) AS listed"
        " FROM freelancer_current f LEFT JOIN freelancer_work w ON w.version_id=f.version_id"
        " WHERE f.version_id IS NOT NULL GROUP BY f.login HAVING count(w.work_id) < f.portfolio_count",
        "a freelancer whose portfolio lists fewer works than the Portfolio tab counts",
    ),
    Check(
        "project_bids_missing",
        "SELECT p.project_id, p.bids_shown AS shown, count(b.bid_id) AS collected"
        " FROM project_page_current p LEFT JOIN bid_current b ON b.project_id=p.project_id"
        " WHERE p.version_id IS NOT NULL GROUP BY p.project_id HAVING count(b.bid_id) < p.bids_shown",
        "a project page that showed more bids than the database has for it",
    ),
)
