"""Fiverr: start the category catalogue collector and keep it running.

A supervisor restarts the catalogue worker after a crash and stops when stop.requested
appears in the collection folder. The worker walks the category listings (with the
filters and sorts of a campaign, if one is given), saves gig pages, rankings and
observed media. Results go to D:/coding-agents/earnings/fiverr-catalogue.sqlite.

    python -X utf8 -B run.py --module fl_curiosity.runs.fiverr_collect --directory data/fiverr/catalogue --workers 8 --media-workers 4 --solve-challenges

Options: --directory PATH (required), --workers N, --media-workers N, --batch-requests N,
--pause SECONDS, --solve-challenges, --category URL (repeat), --campaign PLAN.json.
Autostart after logon: runs/fiverr_autostart.ps1.
"""

from ..fiverr.internals.service import main

if __name__ == "__main__":
    raise SystemExit(main())
