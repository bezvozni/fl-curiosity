"""Run an existing parser CLI with explicit, optional monitoring enabled."""

import argparse
import runpy
import sys

from .telemetry import observe

MODULES = {
    "fl_curiosity.freelancehunt": "freelancehunt",
    "fl_curiosity.fiverr.internals.pipeline": "fiverr",
    "fl_curiosity.fiverr.internals.bulk_details": "fiverr",
    "fl_curiosity.fiverr.internals.search": "fiverr",
    "fl_curiosity.fiverr.internals.gig_loader": "fiverr",
    "fl_curiosity.fiverr.db.gig_writer": "fiverr",
    "fl_curiosity.upwork.upwork": "upwork",
    "fl_curiosity.upwork.details": "upwork",
    "fl_curiosity.upwork.watch": "upwork",
}
# Monitors know these commands by the names they had before Fiverr moved to internals/ and db/.
TELEMETRY_NAMES = {
    "fl_curiosity.fiverr.internals.pipeline": "fl_curiosity.fiverr.pipeline",
    "fl_curiosity.fiverr.internals.bulk_details": "fl_curiosity.fiverr.bulk_details",
    "fl_curiosity.fiverr.internals.search": "fl_curiosity.fiverr.search",
    "fl_curiosity.fiverr.internals.gig_loader": "fl_curiosity.fiverr.gig_loader",
    "fl_curiosity.fiverr.db.gig_writer": "fl_curiosity.fiverr.gig_writer",
}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("module", choices=("fl_curiosity", *MODULES))
    parser.add_argument("arguments", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    arguments = args.arguments
    if arguments[:1] == ["--"]:
        arguments = arguments[1:]
    if args.module == "fl_curiosity":
        # Match the existing argparse CLI, including its optional leading --db.
        positions = [
            i for i, value in enumerate(arguments) if value in ("collect", "monitor", "replay")
        ]
        if not positions or positions[0] + 1 >= len(arguments):
            parser.error("expected collect/monitor/replay and platform")
        project = arguments[positions[0] + 1]
        if project not in ("freelancehunt", "fiverr", "upwork"):
            parser.error("unsupported platform")
    else:
        project = MODULES[args.module]
    previous = sys.argv
    try:
        sys.argv = [args.module, *arguments]
        with observe(project, TELEMETRY_NAMES.get(args.module, args.module)):
            runpy.run_module(args.module, run_name="__main__", alter_sys=True)
    finally:
        sys.argv = previous


if __name__ == "__main__":
    main()
