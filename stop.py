"""Stopping a collector is killing its process tree (Ars, 2026-12-06, issue #85).

Every page is saved in its own transaction, so a killed collector loses at most the page it
was fetching; that page is still 'running' and the next start returns it to 'pending'. To
keep a collector down, also disable its Windows autostart task. There are no STOP files.

    python -X utf8 -B run.py --module fl_curiosity.stop upwork|freelancehunt|fiverr

The process to kill is read from the collector's receipt (RECEIPTS); --pid kills any tree.
"""

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

from .paths import FIVERR_DATA, FREELANCEHUNT_V2_WATCH, UPWORK_DATA

# The receipt that names the top process of each collector, and the key of its PID.
RECEIPTS = {
    "upwork": (UPWORK_DATA / "all-orders" / "service.json", "pid"),
    "freelancehunt": (FREELANCEHUNT_V2_WATCH / "supervisor.json", "pid"),
    "fiverr": (FIVERR_DATA / "collect" / "status.json", "pid"),
}


def kill_tree(pid, *, run=subprocess.run, kill=os.kill):
    """Kill a process and all its children; True when something was killed."""
    if os.name == "nt":
        # A killed parent does not take its children on Windows; /T walks the tree.
        done = run(
            ["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True, check=False
        )
        return done.returncode == 0
    children = run(["pgrep", "-P", str(pid)], capture_output=True, text=True, check=False)
    for line in children.stdout.split():
        kill_tree(int(line), run=run, kill=kill)
    try:
        kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        return False
    return True


def receipt_pid(path, key):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8")).get(key)
    except (OSError, ValueError, AttributeError):
        return None
    return value if type(value) is int and value > 0 else None


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("collector", nargs="?", choices=sorted(RECEIPTS))
    cli.add_argument("--pid", type=int)
    cli.add_argument("--receipt", type=Path, help="another receipt file of the same collector")
    args = cli.parse_args(argv)
    pid = args.pid
    if pid is None:
        if args.collector is None:
            cli.error("name a collector or give --pid")
        path, key = RECEIPTS[args.collector]
        pid = receipt_pid(args.receipt or path, key)
        if pid is None:
            print(f"no process recorded in {args.receipt or path}", file=sys.stderr)
            return 1
    killed = kill_tree(pid)
    print(json.dumps({"pid": pid, "killed": killed}))
    return 0 if killed else 1


if __name__ == "__main__":
    raise SystemExit(main())
