"""Fail a pull request that does not say who did the work and how.

Labels on the PR: one of each prefix in LABELS. Every commit of the PR
(merges excepted) carries the lines in TRAILERS, for example:

    Harness: Claude Code
    Model: Opus 5.5
    Effort: low
    Role: author

Run by .github/workflows/marks.yml; locally:
    python .github/scripts/check_marks.py EVENT.json BASE_SHA HEAD_SHA
"""

import json
import re
import subprocess
import sys

LABELS = ("role:", "harness:", "model:", "effort:")
TRAILERS = ("Harness", "Model", "Effort", "Role")


def missing_labels(names):
    return [prefix for prefix in LABELS if not any(name.startswith(prefix) for name in names)]


def missing_trailers(message):
    return [
        key for key in TRAILERS if not re.search(rf"^{key}:[ \t]*\S", message, flags=re.MULTILINE)
    ]


def commits(base, head):
    out = subprocess.run(
        ["git", "log", "--no-merges", "--format=%H%x00%B%x01", f"{base}..{head}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for chunk in out.split("\x01"):
        if chunk.strip():
            sha, _, message = chunk.strip("\n").partition("\x00")
            yield sha, message


def main(event_path, base, head):
    with open(event_path, encoding="utf-8") as handle:
        event = json.load(handle)
    problems = []
    labels = [label["name"] for label in event["pull_request"].get("labels", [])]
    for prefix in missing_labels(labels):
        problems.append(f"PR has no {prefix}* label")
    for sha, message in commits(base, head):
        lacking = missing_trailers(message)
        if lacking:
            problems.append(f"{sha[:7]} lacks: {', '.join(lacking)}")
    for problem in problems:
        print(f"::error::{problem}")
    if not problems:
        print("Labels and commit marks are present.")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))
