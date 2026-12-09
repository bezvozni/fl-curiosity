"""Project hooks of scripts/deploy.py: restart the collectors and check that they came back.

    python scripts/deploy_hooks.py restart --data DIR --task "Earnings Collectors"
    python scripts/deploy_hooks.py health --data DIR

restart stops every collector by its receipt (<data>/<site>/collect/status.json, the receipt
collector.stop reads), writes <data>/deploy-restart.json with the time and the stopped PIDs,
and runs the scheduled task that starts the collectors. A receipt older than --fresh seconds
is not trusted: its PID may belong to another process by now, so nothing is killed for it.

health passes when every collector wrote its receipt after that restart from a process that
was not seen before it, and, when DEPLOY_SHA is set (deploy.py sets it for its hooks), when
every collector's launch after the restart in <data>/instances.jsonl ran that commit.
deploy.py repeats it (health_tries, health_wait) while the collectors start.

Stopping a collector is killing its process tree; every page is saved in its own transaction,
so the next start returns an unfinished page to the queue (collector.stop).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from collector.stop import kill_tree  # noqa: E402

SITES = ("upwork", "fiverr", "freelancehunt")
MARKER = "deploy-restart.json"
LAUNCHES = "instances.jsonl"  # collector.instance appends one line per launch


def now():
    return datetime.now(timezone.utc)


def receipt(data, site):
    """The collector's status.json as a dict, or None when it is missing or unreadable."""
    path = Path(data) / site / "collect" / "status.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def updated_at(entry):
    try:
        moment = datetime.fromisoformat(str(entry.get("updated_at")))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment


def pid_of(entry):
    value = entry.get("pid")
    return value if type(value) is int and value > 0 else None


def restart(data, task, sites=SITES, fresh=600, *, clock=now, kill=kill_tree, run=subprocess.run):
    """Stop the collectors, record what was stopped, start them by the scheduled task."""
    started = clock()
    stopped = {}
    seen = {}
    for site in sites:
        entry = receipt(data, site)
        pid = pid_of(entry) if entry else None
        moment = updated_at(entry) if entry else None
        if pid is None or moment is None:
            print(f"{site}: no receipt, nothing to stop")
            continue
        seen[site] = pid
        age = (started - moment).total_seconds()
        if age > fresh:
            print(f"{site}: receipt is {round(age)} s old, PID {pid} not trusted, nothing stopped")
            continue
        killed = kill(pid)
        stopped[site] = pid
        print(f"{site}: stopped PID {pid}" + ("" if killed else " (already gone)"))
    marker = {"time": started.isoformat(), "stopped": stopped, "seen": seen}
    Path(data, MARKER).write_text(json.dumps(marker, indent=1), encoding="utf-8")
    done = run(["schtasks", "/Run", "/TN", task], capture_output=True, text=True, check=False)
    print(f"task {task!r}: " + (done.stdout or done.stderr).strip())
    return 0 if done.returncode == 0 else 1


def launches_since(data, since):
    """Launch records of collector.instance written after the restart."""
    try:
        lines = Path(data, LAUNCHES).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        moment = updated_at({"updated_at": record.get("at")}) if isinstance(record, dict) else None
        if moment is not None and moment > since:
            found.append(record)
    return found


def problems(data, sites=SITES, sha=None):
    """Why the restart is not confirmed yet; empty when every collector is back."""
    try:
        marker = json.loads(Path(data, MARKER).read_text(encoding="utf-8"))
        since = datetime.fromisoformat(marker["time"])
        old = set(marker.get("seen", {}).values()) | set(marker.get("stopped", {}).values())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return [f"no {MARKER}: run restart first"]
    launches = launches_since(data, since) if sha else []
    found = []
    for site in sites:
        entry = receipt(data, site)
        moment = updated_at(entry) if entry else None
        if moment is None or moment <= since:
            found.append(f"{site}: no receipt since the restart")
        elif pid_of(entry) is None or pid_of(entry) in old:
            found.append(f"{site}: receipt from a process that ran before the restart")
        elif sha and not any(
            record.get("commit") == sha and site in " ".join(map(str, record.get("argv") or []))
            for record in launches
        ):
            found.append(f"{site}: no launch of {sha[:7]} since the restart")
    return found


def main(argv=None):
    cli = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    commands = cli.add_subparsers(dest="command", required=True)
    for name in ("restart", "health"):
        command = commands.add_parser(name)
        command.add_argument("--data", required=True, type=Path, help="FL_CURIOSITY_DATA_DIR")
        command.add_argument("--sites", default=",".join(SITES))
        if name == "restart":
            command.add_argument("--task", required=True, help="scheduled task to run")
            command.add_argument("--fresh", type=float, default=600)
    args = cli.parse_args(argv)
    sites = tuple(site for site in args.sites.split(",") if site)
    if args.command == "restart":
        return restart(args.data, args.task, sites, args.fresh)
    found = problems(args.data, sites, os.environ.get("DEPLOY_SHA") or None)
    for problem in found:
        print(problem)
    if not found:
        print("all collectors restarted")
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
