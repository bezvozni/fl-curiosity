"""Freelancehunt: release, deploy and roll back the collector.

    python -X utf8 -B run.py --module fl_curiosity.runs.fh_deploy test            # check main on fresh test databases
    python -X utf8 -B run.py --module fl_curiosity.runs.fh_deploy cut --ref main  # tag a tested commit fh-YYYY.MM.DD-N
    python -X utf8 -B run.py --module fl_curiosity.runs.fh_deploy deploy TAG --solve-challenges
    python -X utf8 -B run.py --module fl_curiosity.runs.fh_deploy rollback --solve-challenges
    python -X utf8 -B run.py --module fl_curiosity.runs.fh_deploy status

Production runs from its own copy D:/coding-agents/earnings/.prod-fh on a tag, never from
the development folder. A deploy lets the old collector finish its accepted work first.
"""

from ..freelancehunt.internals.deploy import main

if __name__ == "__main__":
    raise SystemExit(main())
