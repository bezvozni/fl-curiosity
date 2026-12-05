"""Fiverr: fill the v7 database from the pages the catalogue already fetched; no requests.

Reads data/fiverr/catalogue/queue.sqlite (every fetched page is kept there), parses each page
with the current code and saves it into D:/coding-agents/earnings/fiverr-v7.sqlite, oldest
page first, so history lands in the snapshot journals in order. Prints saved, failed and
skipped pages per kind, with the first errors. Use it after a parser fix too: a page that
fails shows what changed on the site.

    python -X utf8 -B run.py --module fl_curiosity.runs.fiverr_replay
    python -X utf8 -B run.py --module fl_curiosity.runs.fiverr_replay --kind gig --limit 1000 --db D:/coding-agents/earnings/fiverr-v7-check.sqlite

Options: --queue PATH, --db PATH, --kind KIND (repeat), --limit N.
"""

from ..fiverr.replay import main

if __name__ == "__main__":
    raise SystemExit(main())
