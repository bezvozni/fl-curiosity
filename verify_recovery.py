"""Run restored contracts and the optional historical migration regression."""

import argparse
import os
from pathlib import Path
import tempfile
import unittest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--legacy-root",
        type=Path,
        help="Optional preserved data for the full v5 migration regression",
    )
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parent
    temporary = root / "data/tmp/tests"
    temporary.mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = str(temporary)
    os.environ["TMPDIR"] = str(temporary)
    # Tests never open the real result databases in the earnings root.
    os.environ["FL_CURIOSITY_RESULTS_DIR"] = str(temporary / "results")
    if args.legacy_root:
        os.environ["PARSER_LEGACY_ROOT"] = str(args.legacy_root.resolve())
    modules = []
    for group in ("core", "fiverr", "freelancehunt", "upwork"):
        modules.extend(
            f"fl_curiosity.tests.{group}.{p.stem}"
            for p in sorted((root / "tests" / group).glob("test*.py"))
        )
    suite = unittest.defaultTestLoader.loadTestsFromNames(modules)
    from .paths import TMP_DIR
    from .tests.database_guard import runner

    result = runner(temporary, TMP_DIR, verbosity=1).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
