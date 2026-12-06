"""Freelancehunt: start the collector and keep it running.

One process does both jobs of the collector:
1. fresh projects: the API list is read every minute, new projects are queued first;
2. backfill: between those reads, workers take project pages (bids, files), employers,
   freelancers and portfolio works, and refresh projects every 15 minutes.

Its folder is data/freelancehunt/v2 by default and results go to
D:/coding-agents/earnings/freelancehunt-v2.sqlite. To stop it, kill its process tree:
run.py --module fl_curiosity.stop freelancehunt (and disable its autostart to keep it down). A production start goes
through runs/fh_deploy.py; this command is for a manual start:

    python -X utf8 -B run.py --module fl_curiosity.runs.fh_collect --workers 8 --solve-challenges

Options: --workers N, --folder PATH, --db PATH, --provider ID, --solve-challenges.
"""

from ..freelancehunt.internals.supervise import main

if __name__ == "__main__":
    raise SystemExit(main())
