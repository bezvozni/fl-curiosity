"""Upwork: collect into one database (upwork.sqlite) and keep collecting.

The queue of pages lives in the same database (upwork/collect.py). The newest jobs page is
read every half minute, every new job's page soon after, and the searches split by the
site's categories and filters walk the older jobs. Debug files of failed pages go to the
collector folder (default data/upwork/collect).

    python -X utf8 -B run.py --module fl_curiosity.runs.upwork_collect --workers 8

Options: --db PATH, --directory PATH, --workers N, --max-requests N (a probe: stops when
done or idle). CAPTCHA is solved by the gateway.
"""

from ..upwork.collect import main

if __name__ == "__main__":
    raise SystemExit(main())
