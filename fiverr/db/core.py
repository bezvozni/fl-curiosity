"""Fiverr result database: the shared layout of results.py with Fiverr's entity kinds.

Each kind module in kinds/ returns what its page saw (``records(data)``); results.saving
turns that into the kind's save(db, data, observed_at). Every entity kind below gets a view
of its own name with its latest version (``SELECT * FROM gig``).
"""

from ... import results

# Entity kinds kept in the database (a page kind such as directory saves none).
KINDS = (
    "gig",
    "seller",
    "review",
    "category",
    "portfolio",
    "portfolio_project",
    "listing_page",
)

saving = results.saving
transaction = results.transaction


def prepare(database):
    results.prepare(database, KINDS)
