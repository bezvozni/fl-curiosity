"""Detailed gig observations: append-only, no canonical entity upserts."""

from pathlib import Path
from .fiverr_observations import persist_detail, import_audit, DEFAULT_DATABASE, encode

if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--import-audit", type=Path, required=True)
    parser.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    args = parser.parse_args()
    print(encode({"observation_id": import_audit(args.import_audit, args.database)}))
