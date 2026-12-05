"""Check the pinned Python style without changing source files."""

from pathlib import Path
import sys


def main():
    root = Path(__file__).resolve().parent
    local_tools = root / "data" / "dev-tools"
    if local_tools.is_dir():
        sys.path.insert(0, str(local_tools))
    try:
        import black
    except ImportError:
        print(
            "Install fl-curiosity/requirements-dev.txt into fl-curiosity/data/dev-tools before checking style.",
            file=sys.stderr,
        )
        return 2
    black.main(
        args=["--config", str(root / "pyproject.toml"), "--check", "--no-cache", str(root)],
        prog_name="black",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
