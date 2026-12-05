"""Freelancehunt: re-parse saved pages with the current code, offline.

Shows which saved captures now parse the same, differently or fail; for a site change:

    python -X utf8 -B run.py --module fl_curiosity.runs.fh_replay --kind project --limit 500

Keep a capture as a regression sample, or refresh samples after an intended change:

    python -X utf8 -B run.py --module fl_curiosity.runs.fh_replay --sample 12345 project-nda
    python -X utf8 -B run.py --module fl_curiosity.runs.fh_replay --refresh-samples
"""

from ..freelancehunt.replay import main

if __name__ == "__main__":
    raise SystemExit(main())
