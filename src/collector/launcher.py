"""Start a command after marking the launch as the main or a test version.

``main`` is the console script ``fl-curiosity`` and the body of run.py:

    fl-curiosity collect fiverr|upwork|freelancehunt [collector options]
    fl-curiosity --module <package>.<module> [module options]

A module is one of the packages in src/: collector, fiverr, upwork or freelancehunt.
"""

import runpy
import sys

PACKAGES = ("collector", "fiverr", "upwork", "freelancehunt")
# Module names of the single fl_curiosity package (before ADR-0016), still used by the
# scheduled launches on the collecting computer.
OLD_MODULES = {
    "fl_curiosity.runs.fiverr_collect": "fiverr.collect",
    "fl_curiosity.runs.upwork_collect": "upwork.collect",
    "fl_curiosity.runs.freelancehunt_collect": "freelancehunt.collect",
    "fl_curiosity.runs.morning_report": "collector.report",
}


def bind_instance(arguments):
    """Mark this launch as the main or a test version before parser code runs."""
    from collector import instance, paths

    try:
        instance.bind(paths.REPO_ROOT, paths.DATA_DIR, paths.RESULTS_DIR, arguments)
    except instance.InstanceError as error:
        raise SystemExit(f"fl-curiosity: {error}") from None


def module_to_run(name):
    """The module to run for --module NAME, or an exit with the packages it may name."""
    name = OLD_MODULES.get(name, name)
    if name.split(".")[0] not in PACKAGES or "." not in name:
        raise SystemExit(f"--module requires a module of {', '.join(PACKAGES)}")
    return name


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else list(argv)
    bind_instance(arguments)
    module = "collector.cli"
    if arguments[:1] == ["--module"]:
        if len(arguments) < 2:
            raise SystemExit(f"--module requires a module of {', '.join(PACKAGES)}")
        module, arguments = module_to_run(arguments[1]), arguments[2:]
    sys.argv[1:] = arguments
    # Keep the launcher's __main__ identity for Windows multiprocessing spawn.
    runpy.run_module(module, run_name="__main__", alter_sys=False)
