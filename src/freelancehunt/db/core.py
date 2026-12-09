"""Freelancehunt result database: freelancehunt.sqlite in the shared layout of storage.

The tables and the meaning of every column are in schema.sql beside this file; each kind
module in kinds/ returns what its page saw (``records(data)``) and storage.saving writes it.
"""

from pathlib import Path

from collector import storage
from .rules import RULES

SCHEMA = (Path(__file__).with_name("schema.sql")).read_text(encoding="utf-8")


def prepare(database):
    storage.prepare(database, SCHEMA, RULES)
