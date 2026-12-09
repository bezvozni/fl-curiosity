"""Upwork and Fiverr: the morning report on what the collectors added overnight.

Read-only, no requests: growth of each result table and journal, collector state and why it
stopped, Upwork freshness (publication → found → job page). CAPTCHA spending is the
gateway's. Exit code 1 when the report lists a problem.

    python -X utf8 -B run.py --module fl_curiosity.runs.morning_report --hours 12
    python -X utf8 -B run.py --module fl_curiosity.runs.morning_report --json

Options: --hours N (default 12), --json.
"""

from ..report import main

if __name__ == "__main__":
    raise SystemExit(main())
