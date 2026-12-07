"""Freelancehunt result database: freelancehunt.sqlite in the shared layout of results.py.

The tables and the meaning of every column are in schema.sql beside this file; each kind
module in kinds/ returns what its page saw (``records(data)``) and results.saving writes it.
"""

from pathlib import Path

from ... import results

SCHEMA = (Path(__file__).with_name("schema.sql")).read_text(encoding="utf-8")

saving = results.saving
transaction = results.transaction


def prepare(database):
    results.prepare(database, SCHEMA)
