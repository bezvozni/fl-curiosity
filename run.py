"""Native entry point for the fl-curiosity project.

The directory keeps its human-readable name. Python modules use fl_curiosity.
Workers spawned by multiprocessing execute this file and load the same package.
"""

import importlib.util
from pathlib import Path
import runpy
import sys
import unittest

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))
spec = importlib.util.spec_from_file_location(
    "fl_curiosity", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)]
)
package = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = package
spec.loader.exec_module(package)


def bind_instance(arguments):
    """Mark this launch as the main or a test version before parser code runs."""
    from fl_curiosity import instance, paths

    try:
        instance.bind(paths.REPO_ROOT, paths.DATA_DIR, paths.RESULTS_DIR, arguments)
    except instance.InstanceError as error:
        raise SystemExit(f"fl-curiosity: {error}") from None


def main():
    arguments = sys.argv[1:]
    if arguments[:1] == ["--tests"]:
        unittest.main(module=None, argv=[sys.argv[0], *arguments[1:]])
        return
    bind_instance(arguments)
    module = "fl_curiosity.__main__"
    if arguments[:1] == ["--module"]:
        if len(arguments) < 2 or not arguments[1].startswith("fl_curiosity."):
            raise SystemExit("--module requires a fl_curiosity module")
        module, arguments = arguments[1], arguments[2:]
    sys.argv[1:] = arguments
    # Keep the launcher's __main__ identity for Windows multiprocessing spawn.
    runpy.run_module(module, run_name="__main__", alter_sys=False)


if __name__ == "__main__":
    main()
