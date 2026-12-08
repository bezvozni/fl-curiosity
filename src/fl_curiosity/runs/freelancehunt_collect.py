"""Freelancehunt: collect into one database (freelancehunt.sqlite) and keep collecting.

The queue of pages lives in the same database (freelancehunt/collect.py). The API projects
feed is read every minute, every new project's page soon after, then its employer, bidders,
their reviews and portfolio works. Debug files of failed pages go to the collector folder
(default data/freelancehunt/collect); downloaded files to downloads/freelancehunt.

    python -X utf8 -B run.py --module fl_curiosity.runs.freelancehunt_collect --workers 4

Options: --db PATH, --directory PATH, --files PATH, --workers N, --media-workers N,
--max-requests N (a probe: stops when done or idle). CAPTCHA is solved by the gateway.
"""

from ..freelancehunt.collect import main

if __name__ == "__main__":
    raise SystemExit(main())
