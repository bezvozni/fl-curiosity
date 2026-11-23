"""Public database entry point: append-only observation schema v6."""

from pathlib import Path
from .fiverr_observations import (
    DEFAULT_DATABASE,
    connection,
    initialize,
    encode,
    run_identity,
    persist_run,
    import_saved_runs,
)

if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--import-runs", type=Path, required=True)
    ap.add_argument("--database", type=Path, default=DEFAULT_DATABASE)
    args = ap.parse_args()
    print(encode({"imported_runs": len(import_saved_runs(args.import_runs, args.database))}))
