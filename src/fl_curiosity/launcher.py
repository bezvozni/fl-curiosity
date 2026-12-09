"""Start a command of the package after marking the launch as the main or a test version.

``launch`` is the console script ``fl-curiosity`` and the body of run.py:

    fl-curiosity collect fiverr|upwork|freelancehunt [collector options]
    fl-curiosity --module fl_curiosity.<module> [module options]
"""

import runpy
import sys


def bind_instance(arguments):
    """Mark this launch as the main or a test version before parser code runs."""
    from fl_curiosity import instance, paths

    try:
        instance.bind(paths.REPO_ROOT, paths.DATA_DIR, paths.RESULTS_DIR, arguments)
    except instance.InstanceError as error:
        raise SystemExit(f"fl-curiosity: {error}") from None


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else list(argv)
    bind_instance(arguments)
    module = "fl_curiosity.cli"
    if arguments[:1] == ["--module"]:
        if len(arguments) < 2 or not arguments[1].startswith("fl_curiosity."):
            raise SystemExit("--module requires a fl_curiosity module")
        module, arguments = arguments[1], arguments[2:]
    sys.argv[1:] = arguments
    # Keep the launcher's __main__ identity for Windows multiprocessing spawn.
    runpy.run_module(module, run_name="__main__", alter_sys=False)
