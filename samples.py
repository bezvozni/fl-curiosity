"""Saved sample pages of every entity: a real page, its URL and what it must parse into.

A sample is tests/fixtures/<platform>/samples/<kind>-<name>.json::

    {"kind": "gig", "url": "https://...", "body": "<path under tests/fixtures>",
     "expected": <parse result as JSON> or {"parse_error": "<type>: <message>"}}

tests/core/test_entity_contract.py re-parses every sample on every run, so a change in a
parser that alters a real page's result shows up as a field diff. Samples are how a site
change is fixed (docs/adr/0006-layout-for-editing.md):

1. a page that failed in collection lies in <state>/incidents/ (``*.json`` + ``*.body.gz``);
2. ``--from-incident INCIDENT.json NAME`` turns it into a sample (expected = today's result,
   often a parse error);
3. fix the parse in <platform>/kinds/<kind>.py;
4. ``--refresh`` writes the new results; review the diff of the sample files.

Commands (from earnings): python -X utf8 -B fl-curiosity/run.py --module fl_curiosity.samples
    --platform fiverr --check
    --platform fiverr --add KIND NAME URL BODY_FILE
    --platform upwork --from-incident PATH/TO/INCIDENT.json NAME
    --platform upwork --refresh [--kind KIND]

Freelancehunt keeps its own sample format (freelancehunt/replay.py, raw API JSON).
"""

import argparse
import gzip
import importlib
import json
from pathlib import Path
import shutil

from .paths import REPO_ROOT

FIXTURES = REPO_ROOT / "tests" / "fixtures"
# Platforms whose kinds follow kind.Kind: parse(body, url).
PLATFORMS = ("fiverr", "upwork")


def registry(platform):
    """The platform's kinds package: ENTITIES, BY_KIND and kind_of."""
    return importlib.import_module(f"fl_curiosity.{platform}.kinds")


def folder(platform):
    return FIXTURES / platform / "samples"


def normal(value):
    """The JSON form of a parse result: tuples become lists, dates and other objects text."""
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def outcome(kind, body, url):
    """What a page parses into today, or the parse error, in the form samples store."""
    try:
        return normal(kind.parse(body, url))
    except Exception as error:  # noqa: BLE001 - the error is the sample's recorded outcome
        return {"parse_error": f"{type(error).__name__}: {error}"}


def body_of(sample):
    data = (FIXTURES / sample["body"]).read_bytes()
    return gzip.decompress(data) if sample["body"].endswith(".gz") else data


def load(platform, kind=None):
    """(path, sample) of every sample of the platform, by file name."""
    found = []
    for path in sorted(folder(platform).glob("*.json")):
        sample = json.loads(path.read_text(encoding="utf-8"))
        if kind is None or sample["kind"] == kind:
            found.append((path, sample))
    return found


def differences(old, new, path="", limit=20):
    """Paths where new differs from old, at most ``limit``."""
    found = []
    if isinstance(old, dict) and isinstance(new, dict):
        for key in sorted(set(old) | set(new), key=str):
            if key not in new:
                found.append(f"{path}{key}: missing now")
            elif key not in old:
                found.append(f"{path}{key}: new")
            else:
                found.extend(differences(old[key], new[key], f"{path}{key}.", limit))
            if len(found) >= limit:
                break
    elif isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        for index, (a, b) in enumerate(zip(old, new)):
            found.extend(differences(a, b, f"{path}{index}.", limit))
            if len(found) >= limit:
                break
    elif old != new:
        found.append(path.rstrip(".") or "(whole value)")
    return found[:limit]


def write(path, sample):
    text = json.dumps(sample, ensure_ascii=False, indent=1, sort_keys=True)
    path.write_text(text + "\n", encoding="utf-8")


def add(platform, kind_name, name, url, body_file):
    """Save a page as a sample; a body outside tests/fixtures is copied next to the sample."""
    kinds = registry(platform)
    kind = kinds.BY_KIND[kind_name] if kind_name else kinds.kind_of(url)
    if kind is None or not kind.matches(url):
        raise SystemExit(f"no {platform} kind matches {url}")
    body_file = Path(body_file).resolve()
    target = folder(platform)
    target.mkdir(parents=True, exist_ok=True)
    try:
        body = body_file.relative_to(FIXTURES).as_posix()
    except ValueError:
        suffix = ".body.gz" if body_file.name.endswith(".gz") else ".body"
        copy = target / f"{kind.kind}-{name}{suffix}"
        shutil.copyfile(body_file, copy)
        body = copy.relative_to(FIXTURES).as_posix()
    sample = {"kind": kind.kind, "url": url, "body": body}
    sample["expected"] = outcome(kind, body_of(sample), url)
    path = target / f"{kind.kind}-{name}.json"
    write(path, sample)
    return path


def add_from_incident(platform, incident_file, name):
    """A collection incident (incidents/<n>.json with its page <n>.body.gz) as a sample."""
    incident_file = Path(incident_file)
    incident = json.loads(incident_file.read_text(encoding="utf-8"))
    if not incident.get("body_file"):
        raise SystemExit(f"{incident_file} kept no page")
    body_file = incident_file.parent / incident["body_file"]
    return add(platform, None, name, incident["url"], body_file)


def check(platform, kind=None):
    """{sample file name: differences} for every sample whose page parses differently now."""
    kinds = registry(platform)
    changed = {}
    for path, sample in load(platform, kind):
        now = outcome(kinds.BY_KIND[sample["kind"]], body_of(sample), sample["url"])
        if now != sample["expected"]:
            changed[path.name] = differences(sample["expected"], now) or ["(order or type)"]
    return changed


def refresh(platform, kind=None):
    """Write today's parse results into the samples; returns the names that changed."""
    kinds = registry(platform)
    changed = []
    for path, sample in load(platform, kind):
        now = outcome(kinds.BY_KIND[sample["kind"]], body_of(sample), sample["url"])
        if now != sample["expected"]:
            sample["expected"] = now
            write(path, sample)
            changed.append(path.name)
    return changed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--platform", choices=PLATFORMS, required=True)
    parser.add_argument("--kind")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true")
    action.add_argument("--refresh", action="store_true")
    action.add_argument("--add", nargs=4, metavar=("KIND", "NAME", "URL", "BODY_FILE"))
    action.add_argument("--from-incident", nargs=2, metavar=("INCIDENT_JSON", "NAME"))
    args = parser.parse_args(argv)
    if args.add:
        print(add(args.platform, *args.add))
    elif args.from_incident:
        print(add_from_incident(args.platform, *args.from_incident))
    elif args.refresh:
        print(json.dumps(refresh(args.platform, args.kind), ensure_ascii=False, indent=1))
    else:
        changed = check(args.platform, args.kind)
        print(json.dumps(changed, ensure_ascii=False, indent=1))
        if changed:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
