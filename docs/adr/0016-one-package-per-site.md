# ADR-0016: The shared collector and one package per site in src/

- **Status:** Accepted (supersedes the package layout of [ADR-0015](0015-src-layout-and-pytest.md))
- **Date:** 2026-12-09
- **Decided by:** the maintainer (Ars), in the project discussion of 2026-12-09

## Context

ADR-0015 put all code in one package, `src/fl_curiosity/`. Every path then read
`fl-curiosity/src/fl_curiosity/fiverr/...`: the repository's name, `src`, the repository's name
again. The repetition carries no information and distracts a reader; the single package also
hid that the code is a shared collector plus three independent sites. The result databases
already live outside the repository, so nothing else needed one package root.

## Decision

- `src/` holds four top-level packages: `collector` (what every site shares: the page-kind
  contract, queue workers, storage and integrity, the gateway client, file downloads,
  telemetry, the command line, the morning report, samples, entity maps) and one package per
  site, `fiverr`, `upwork`, `freelancehunt`. A site imports `collector`; `collector` imports a
  site only by name at run time (`importlib`), never statically.
- The former `collection/` subpackage is flattened into `collector/` (`kind.py`, `site.py`,
  `pages.py`, `incidents.py`, `workers.py` for the old `collection/collector.py`,
  `platform_cli.py` for the old `collection/cli.py`); the one-line `runs/` wrappers are gone:
  `--module <site>.collect` and `--module collector.report` run the same code.
- The distribution keeps the name `fl-curiosity` and the console script `fl-curiosity`;
  `python -m collector` and `python run.py` are equivalent. `run.py --module` accepts a module of
  the four packages, and still maps the four old scheduled names
  `fl_curiosity.runs.<site>_collect` and `fl_curiosity.runs.morning_report` so launches on the
  collecting computer keep working until they are rewritten.
- Telemetry names do not change: the logger stays `fl_curiosity`, the tracer and meter
  `fl_curiosity.collector` ([MONITORING.md](../../MONITORING.md)), so dashboards keep working.
- The rest of ADR-0015 stands: tests in `tests/`, pytest, Black, Ruff, mypy, LF endings.

## Alternatives

- Move `fl_curiosity/` to the repository root (flat layout): removes `src/`, but still repeats
  the repository's name in every path and keeps one package for four parts.
- Keep ADR-0015: the standard `src/<name>/` layout, rejected for the repetition above.

## Consequences

- **Pros:** paths say what they are (`src/upwork/kinds/job.py`, `src/collector/gateway.py`);
  the shared code and each site are separate units with their own imports.
- **Trade-offs:** four generic top-level names (`collector`, `fiverr` …) in an environment where
  the project is installed; the project is an application, not a library, so this is accepted.
  `paths.SOURCE_ROOT` is `src/`, `paths.REPO_ROOT` the checkout. The guards strip `src/` and
  allow the network only in `collector/gateway.py` and `<site>/fetch.py`.

## Verification

- `tests/core/test_layout.py` — `src/` holds exactly the four packages, there is no
  `fl_curiosity` package, `run.py` works from any directory, old scheduled names still run.
- `tests/core/test_check_guards.py` — the network guard on the new paths.
- `tests/fiverr/test_layout.py` — layers inside a site package.
