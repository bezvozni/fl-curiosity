"""Launcher for a checkout that is not installed: ``python run.py <command>``.

The package lives in src/fl_curiosity. An installed package runs the same commands as
``fl-curiosity <command>`` or ``python -m fl_curiosity <command>``; this file only puts
src/ on the import path first, so scheduled launches keep working from a plain checkout.

    python -X utf8 -B run.py collect upwork
    python -X utf8 -B run.py --module fl_curiosity.runs.upwork_collect
"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from fl_curiosity.launcher import main  # noqa: E402

if __name__ == "__main__":
    main()
