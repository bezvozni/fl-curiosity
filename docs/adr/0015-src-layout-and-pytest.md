# ADR-0015: src layout, an installable package and pytest

- **Status:** Accepted (supersedes the runner part of [ADR-0004](0004-unified-tests-and-offline-ci.md)); the package layout superseded by [ADR-0016](0016-one-package-per-site.md)
- **Date:** 2026-12-08

## Context

The repository root was the package itself: `run.py` loaded it by path, dependencies were
spread over three requirements files, and tests ran through home-made runners (`check.py`,
`verify_recovery.py`, `check_style.py`). Nothing could be installed, linted or tested with the
standard tools, and the recovery manifests of November 2026 were no longer used (issue #164).

## Decision

- The package lives in `src/fl_curiosity/`; `pyproject.toml` declares it with extras `media`,
  `telemetry` and `dev` and the console script `fl-curiosity`. `python -m fl_curiosity` works too.
- `run.py` stays as a thin launcher for a checkout that is not installed: the scheduled
  launches `run.py --module fl_curiosity.runs.<site>_collect` keep working unchanged.
- Tests live in `tests/` beside `src/` and run with pytest (`tests/conftest.py` keeps the
  temporary folders and the database guard). Repository guards are `tests/guards.py`, run by a
  test. CI runs Black, Ruff (pyflakes and pycodestyle), mypy and pytest on Python 3.11 and 3.13.
- Source files use LF line endings (`.gitattributes`); saved pages keep their bytes.

## Consequences

- **Pros:** standard install, lint and test commands; tests no longer ship inside the package.
- **Trade-offs:** paths inside the package are `paths.PACKAGE_ROOT`, the checkout is
  `paths.REPO_ROOT`; the guards strip `src/fl_curiosity/` before applying their code rules.

## Verification

- `tests/core/test_layout.py` — the package is imported from `src/`, `run.py` works from any directory.
- `tests/core/test_check_guards.py` — the guards pass on the repository and catch synthetic violations.
- `.github/workflows/ci.yml` — Black, Ruff and pytest on every pull request.
