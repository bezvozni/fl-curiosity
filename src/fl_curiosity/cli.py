"""fl-curiosity commands.

    fl-curiosity collect fiverr|upwork|freelancehunt [collector options]
    fl-curiosity integrity --platform fiverr [--full] [--json]
    python -X utf8 -B run.py <command> ...  (a checkout that is not installed)

``collect`` is the same as ``--module fl_curiosity.<platform>.collect``; the options after
a command are its own (``fl-curiosity collect upwork --help``).
"""

import argparse
import importlib
import sys

PLATFORMS = ("fiverr", "upwork", "freelancehunt")
COMMANDS = {
    "collect": "run a platform's collector until it is killed",
    "integrity": "check a result database: what is broken and what is missing",
}


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else argv
    parser = argparse.ArgumentParser(description=__doc__.strip().split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    collect = commands.add_parser("collect", help=COMMANDS["collect"])
    collect.add_argument("platform", choices=PLATFORMS)
    commands.add_parser("integrity", help=COMMANDS["integrity"], add_help=False)
    args, rest = parser.parse_known_args(arguments)
    if args.command == "integrity":
        from .storage import integrity

        return integrity.main(rest)
    module = importlib.import_module(f"fl_curiosity.{args.platform}.collect")
    return module.main(rest)


if __name__ == "__main__":
    raise SystemExit(main())
