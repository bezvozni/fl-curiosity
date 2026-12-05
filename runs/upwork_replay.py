"""Upwork: fill the v2 database from the pages the collectors already fetched, offline.

Reads upwork-orders.sqlite (the queue with every fetched page) and writes
D:/coding-agents/earnings/upwork-v2.sqlite; no request is made. Also checks a parser fix
on real saved pages:

    python -X utf8 -B run.py --module fl_curiosity.runs.upwork_replay --limit 1000
    python -X utf8 -B run.py --module fl_curiosity.runs.upwork_replay --kind job

Options: --queue PATH, --db PATH, --kind job|search (repeat), --limit N.
"""

from ..upwork.replay import main

if __name__ == "__main__":
    raise SystemExit(main())
