"""fl-curiosity: run one platform's collector.

    fl-curiosity collect fiverr|upwork|freelancehunt [collector options]
    python -X utf8 -B run.py collect ...  (a checkout that is not installed)

The same as ``--module fl_curiosity.<platform>.collect``; options are the collector's own
(``fl-curiosity collect upwork --help``).
"""

import argparse
import importlib
import sys

PLATFORMS = ("fiverr", "upwork", "freelancehunt")


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__.strip().split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect", help="run a platform's collector")
    collect.add_argument("platform", choices=PLATFORMS)
    args, rest = parser.parse_known_args(arguments)
    module = importlib.import_module(f"fl_curiosity.{args.platform}.collect")
    return module.main(rest)


if __name__ == "__main__":
    raise SystemExit(main())
