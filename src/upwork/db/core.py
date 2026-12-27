"""Upwork result database: upwork.sqlite in the shared layout of storage.

The tables and the meaning of every column are in schema.sql beside this file; each kind
module in kinds/ returns what its page saw (``records(data)``) and storage.saving writes it.
"""

from pathlib import Path
import sqlite3

from collector import storage
from .rules import RULES

SCHEMA = (Path(__file__).with_name("schema.sql")).read_text(encoding="utf-8")


# The newest jobs search as the table walk names it (kinds/head.py).
NEWEST = "https://www.upwork.com/nx/search/jobs/?per_page=50&sort=recency"


def prepare(database):
    old = without_briefs(database)
    storage.prepare(database, SCHEMA, RULES)
    if old:
        # The jobs collected before job_brief get theirs from one more walk of the newest jobs
        # (about 25 pages a day of jobs), down to collect.COLLECT_FROM (issue #40).
        with storage.transaction(database) as db:
            db.execute(
                "UPDATE walk SET covered_at=NULL, since_at=NULL, newest_at=NULL, next_url=NULL,"
                " joins_at=NULL, rereads=0 WHERE listing=?",
                (NEWEST,),
            )


def without_briefs(database):
    """Whether this is a database of jobs made before the table job_brief."""
    if not Path(database).exists():
        return False
    db = sqlite3.connect(database)
    try:
        tables = {name for (name,) in db.execute("SELECT name FROM sqlite_master")}
    finally:
        db.close()
    return "job" in tables and "job_brief" not in tables
