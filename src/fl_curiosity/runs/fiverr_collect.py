"""Fiverr: collect into one database (fiverr.sqlite) and keep collecting.

The queue of pages lives in the same database (fiverr/collect.py). The collection starts
from the category directory, walks every category with the seller filters and sorts, and
saves gigs, sellers, all reviews, portfolios and media files. Debug files of failed pages go
to the collector folder (default data/fiverr/collect); media files lie beside the databases in
downloads/fiverr.

    python -X utf8 -B run.py --module fl_curiosity.runs.fiverr_collect --workers 4 --media-workers 2

Options: --db PATH, --files PATH, --directory PATH, --workers N, --media-workers N,
--max-requests N (a probe: stops when done or idle). CAPTCHA is solved by the gateway.
"""

from ..fiverr.collect import main

if __name__ == "__main__":
    raise SystemExit(main())
