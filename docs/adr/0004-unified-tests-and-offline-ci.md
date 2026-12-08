# ADR-0004: All tests in tests/, offline CI

- **Status:** Accepted; the runner superseded by [ADR-0015](0015-src-layout-and-pytest.md)
- **Date:** 2026-12-02

## Context

Tests and fixtures were spread over site folders, some needed the network, and there was no
single gate before a merge.

## Decision

1. Every test and fixture lives under `tests/`; a `test_*` file elsewhere fails the guards.
2. Tests run offline: no gateway, no site, no live database.
3. Fixture and temporary paths come from one module (`tests/paths.py`); temporary state stays in
   `data/tmp/tests`.
4. CI runs the same checks on every pull request.

## Consequences

- **Pros:** one command checks everything; CI needs no secrets or network.
- **Trade-offs:** network behaviour is tested with fake adapters, not live sites.

## Verification

- `tests/guards.py` — the guard `stray_test_file` and the ADR index and verification checks.
- `tests/core/test_check_guards.py` — the guards on synthetic violations.
- `tests/paths.py` — the single registry of fixture and temporary paths.
- `.github/workflows/ci.yml` — Black, Ruff, mypy and pytest on every pull request.
