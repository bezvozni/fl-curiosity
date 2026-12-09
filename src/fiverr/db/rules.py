"""What a Fiverr row must satisfy to be written (rules) and what the database should have
(checks); storage/integrity.py runs them. A rule that a page breaks rejects the page: it is kept as
an incident and retried, then given up (storage.RETRY_PAUSES); collection goes on.
"""

from collector.storage.integrity import Check, Rule

RATING = "BETWEEN 0 AND 5"

RULES = (
    Rule("gig_version", "url", "url GLOB 'https://www.fiverr.com/*'"),
    Rule("gig_version", "title", "title IS NOT NULL AND title <> ''"),
    Rule("gig_version", "seller", "seller_username IS NOT NULL"),
    Rule(
        "gig_version",
        "ratings",
        f"rating {RATING} AND rating_communication {RATING}"
        f" AND rating_quality {RATING} AND rating_value {RATING}",
    ),
    Rule("gig_version", "rated_has_rating", "ratings_count = 0 OR rating IS NOT NULL"),
    Rule(
        "gig_version",
        "counts",
        "ratings_count >= 0 AND reviews_count >= 0 AND favorites >= 0" " AND orders_in_queue >= 0",
    ),
    Rule("gig_version", "price", "min_price_cents > 0"),
    Rule("gig_package", "package_no", "package_no BETWEEN 1 AND 3"),
    Rule("gig_package", "price", "price_cents > 0"),
    Rule("gig_package", "delivery", "delivery_hours > 0"),
    Rule("review_version", "gig", "gig_id IS NOT NULL"),
    Rule("review_version", "rating", f"rating {RATING}"),
    Rule(
        "review_version",
        "created_at",
        "created_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]*'",
    ),
    Rule("review_version", "order", "order_price_max_cents >= 0 AND order_days >= 0"),
    Rule("seller_version", "rating", f"rating {RATING} AND ratings_count >= 0"),
    Rule("seller_version", "rated_has_rating", "ratings_count = 0 OR rating IS NOT NULL"),
    Rule(
        "seller_version",
        "counts",
        "hourly_rate_cents >= 0 AND approved_gigs >= 0"
        " AND portfolio_projects >= 0 AND response_time_hours >= 0",
    ),
    Rule("listing_page_version", "page", "page >= 1 AND reported_total >= 0"),
    Rule("listing_page_gig", "position", "position >= 1"),
    Rule("portfolio_project_version", "counts", "price_cents >= 0 AND items >= 0"),
    Rule("category_page_facet", "gigs", "gigs >= 0"),
)

# Reviews of a gig the database has; the gig page reports how many there are.
REVIEWS_OF_GIG = (
    "SELECT v.gig_id, count(*) AS reviews FROM review r"
    " JOIN review_version v ON v.version_id=r.current_version_id GROUP BY v.gig_id"
)

CHECKS = (
    Check(
        "gig_reviews_missing",
        "SELECT g.gig_id, g.seller_username, g.reviews_count AS reported,"
        " coalesce(c.reviews, 0) AS collected FROM gig_current g"
        f" LEFT JOIN ({REVIEWS_OF_GIG}) c ON c.gig_id=g.gig_id"
        " WHERE g.version_id IS NOT NULL AND coalesce(c.reviews, 0) < g.reviews_count"
        " ORDER BY g.reviews_count - coalesce(c.reviews, 0) DESC",
        "a gig with fewer reviews in the database than its page reports (the seller's review"
        " feed is not read to its end yet, or pages of it were lost)",
    ),
    Check(
        "gig_reviews_extra",
        "SELECT g.gig_id, g.reviews_count AS reported, c.reviews AS collected FROM gig_current g"
        f" JOIN ({REVIEWS_OF_GIG}) c ON c.gig_id=g.gig_id"
        " WHERE g.version_id IS NOT NULL AND c.reviews > g.reviews_count",
        "a gig with more reviews in the database than its page reports (reviews removed on the"
        " site, or attached to the wrong gig)",
    ),
    Check(
        "seller_not_read",
        "SELECT DISTINCT g.seller_username FROM gig_current g JOIN seller s"
        " ON s.username=g.seller_username WHERE g.version_id IS NOT NULL"
        " AND s.current_version_id IS NULL",
        "a seller of a collected gig whose profile is not in the database",
    ),
    Check(
        "seller_gigs_missing",
        "SELECT s.username, s.approved_gigs AS reported, count(sg.gig_id) AS listed"
        " FROM seller_current s LEFT JOIN seller_gig sg ON sg.version_id=s.version_id"
        " WHERE s.version_id IS NOT NULL GROUP BY s.username"
        " HAVING count(sg.gig_id) < s.approved_gigs",
        "a seller whose profile lists fewer gigs than it says it has",
    ),
    Check(
        "portfolio_projects_missing",
        "SELECT p.username, p.projects AS reported, count(v.project_id) AS collected"
        " FROM seller_portfolio p LEFT JOIN portfolio_project_current v"
        " ON v.seller_username=p.username GROUP BY p.username"
        " HAVING count(v.project_id) < p.projects",
        "a seller with fewer portfolio projects in the database than the portfolio reports",
    ),
    Check(
        "gig_without_package",
        "SELECT g.gig_id, g.version_id FROM gig_current g WHERE g.version_id IS NOT NULL"
        " AND NOT EXISTS (SELECT 1 FROM gig_package p WHERE p.version_id=g.version_id)",
        "a gig with no package: every Fiverr gig is sold in at least one",
    ),
)
