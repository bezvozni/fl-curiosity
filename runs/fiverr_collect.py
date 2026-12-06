"""Fiverr: collect into one database (fiverr-v7.sqlite) and keep collecting.

The queue of pages lives in the same database (fiverr/collect.py). The collection starts
from the category directory, walks every category with the seller filters and sorts, and
saves gigs, sellers, all reviews, portfolios and media files. Debug files of failed pages
and downloaded media go to the collector folder (default data/fiverr/collect).

    python -X utf8 -B run.py --module fl_curiosity.runs.fiverr_collect --workers 4 --media-workers 2 --solve-challenges

Options: --db PATH, --directory PATH, --workers N, --media-workers N, --pause SECONDS,
--max-requests N (a probe: stops when done or idle), --solve-challenges.
"""

from ..fiverr.collect import main

if __name__ == "__main__":
    raise SystemExit(main())
