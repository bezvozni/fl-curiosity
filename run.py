"""Launcher for a checkout that is not installed: ``python run.py <command>``.

The code lives in src/: the shared collector and one package per site (fiverr, upwork,
freelancehunt). An installed checkout runs the same commands as ``fl-curiosity <command>`` or
``python -m collector <command>``; this file only puts src/ on the import path first, so
scheduled launches keep working from a plain checkout.

    python -X utf8 -B run.py collect upwork
    python -X utf8 -B run.py --module upwork.collect --workers 8
"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from collector.launcher import main  # noqa: E402

if __name__ == "__main__":
    main()
