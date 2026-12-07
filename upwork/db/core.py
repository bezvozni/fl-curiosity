"""Upwork result database: the shared layout of results.py with Upwork's entity kinds.

Each kind module in kinds/ returns what its page saw (``records(data)``); results.saving
turns that into the kind's save(db, data, observed_at). Every entity kind below gets a view
of its own name with its latest version (``SELECT * FROM job``).
"""

from ... import results

# job: the job page (or {"availability": ...} when Upwork says it is gone or private);
# job_card: the search card, kept once, when the job is first seen.
KINDS = ("job", "job_card")

saving = results.saving
transaction = results.transaction


def prepare(database):
    results.prepare(database, KINDS)
