"""Re-parse saved raw pages with today's code and show what changed; no request is made.

When the site changes or a parse fails in the collector, the answer is offline: every
capture in the watch folder keeps its parsed data and the raw pages it came from. replay
parses those raw pages again and reports, per kind, which captures now parse the same,
differently (with the paths that changed) or fail (with the error).

A capture worth keeping becomes a regression sample: ``--sample CAPTURE_ID NAME`` copies its
raw page into tests/fixtures/freelancehunt/samples/ with today's parse as the expected result,
and tests/freelancehunt/test_samples.py checks every sample on each run. After an intended
parser change, ``--refresh-samples`` rewrites the expected results; the sample diff shows it.
"""

import argparse
from collections import Counter
import json
from pathlib import Path

from ..artifacts import read_json, write_json
from ..paths import FREELANCEHUNT_V2_WATCH
from .kinds import BY_KIND

SAMPLES = Path(__file__).resolve().parents[1] / "tests/fixtures/freelancehunt/samples"
# Top-level fields the shot or the pool add after parsing (downloaded files).
ADDED_AFTER_PARSE = frozenset({"attachment", "downloads"})
EXAMPLES = 5


def normal(value):
    """The JSON form of a value, as captures store it: tuples become lists."""
    return json.loads(json.dumps(value, ensure_ascii=False))


def differences(old, new, path="", limit=20):
    """Paths where new differs from old, at most ``limit``."""
    found = []
    if isinstance(old, dict) and isinstance(new, dict):
        for key in sorted(set(old) | set(new), key=str):
            if not path and key in ADDED_AFTER_PARSE:
                continue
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


def last_raw(folder, capture):
    paths = capture.get("raw_paths") or []
    return read_json(Path(folder) / paths[-1]) if paths else None


def captures(folder, kind=None):
    for path in sorted((Path(folder) / "captures").glob("*.json")):
        capture = read_json(path)
        if kind is None or capture.get("kind") == kind:
            yield path.stem, capture


def replay(folder, kind=None, limit=None):
    totals = Counter()
    examples = {"changed": [], "failed": []}
    for number, (capture_id, capture) in enumerate(captures(folder, kind)):
        if limit is not None and number >= limit:
            break
        kind_name = capture["kind"]
        raw = last_raw(folder, capture)
        if raw is None:
            totals[f"{kind_name}: no raw"] += 1
            continue
        try:
            new = normal(BY_KIND[kind_name].parse(raw))
        except Exception as error:
            totals[f"{kind_name}: failed"] += 1
            if len(examples["failed"]) < EXAMPLES:
                examples["failed"].append(
                    {"capture": capture_id, "kind": kind_name, "error": repr(error)[:300]}
                )
            continue
        changed = differences(capture["data"], new)
        totals[f"{kind_name}: {'changed' if changed else 'same'}"] += 1
        if changed and len(examples["changed"]) < EXAMPLES:
            examples["changed"].append({"capture": capture_id, "kind": kind_name, "paths": changed})
    return {"totals": dict(sorted(totals.items())), **examples}


def save_sample(folder, capture_id, name, samples=SAMPLES):
    capture = read_json(Path(folder) / "captures" / f"{capture_id}.json")
    raw = last_raw(folder, capture)
    if raw is None:
        raise SystemExit(f"capture {capture_id} has no raw page")
    raw_path = samples / f"{name}.raw.json"
    sample_path = samples / f"{name}.json"
    if raw_path.exists() or sample_path.exists():
        raise SystemExit(f"sample {name} already exists")
    expected = normal(BY_KIND[capture["kind"]].parse(raw))
    write_json(raw_path, raw)
    write_json(sample_path, {"kind": capture["kind"], "raw": raw_path.name, "expected": expected})
    return sample_path


def refresh_samples(samples=SAMPLES):
    """Rewrite every sample's expected result with today's parse; review the diff after."""
    changed = []
    for path in sorted(samples.glob("*.json")):
        if path.name.endswith(".raw.json"):
            continue
        sample = read_json(path)
        raw = read_json(samples / sample["raw"])
        expected = normal(BY_KIND[sample["kind"]].parse(raw))
        if expected != sample["expected"]:
            changed.append(
                {"sample": path.name, "paths": differences(sample["expected"], expected)}
            )
            write_json(path, {**sample, "expected": expected})
    return changed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--folder", type=Path, default=FREELANCEHUNT_V2_WATCH)
    parser.add_argument("--kind", choices=sorted(BY_KIND))
    parser.add_argument("--limit", type=int)
    parser.add_argument("--sample", nargs=2, metavar=("CAPTURE_ID", "NAME"))
    parser.add_argument("--refresh-samples", action="store_true")
    args = parser.parse_args(argv)
    if args.refresh_samples:
        print(json.dumps(refresh_samples(), ensure_ascii=False, indent=1))
        return 0
    if args.sample:
        print(save_sample(args.folder, *args.sample))
        return 0
    print(json.dumps(replay(args.folder, args.kind, args.limit), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
