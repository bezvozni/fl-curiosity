# Architecture decision records

Each record states one decision, why it was taken and which tests enforce it. An accepted record
is not rewritten: a changed decision is a new record that supersedes the old one.

| ID | Status | Decision | Enforced by |
|---|---|---|---|
| [ADR-0001](0001-request-gateway-only-network.md) | Accepted | The request gateway is the only network layer | `tests/guards.py`, `tests/core/test_gateway.py` |
| [ADR-0002](0002-immutable-raw-and-pure-parsing.md) | Accepted | Fetch → pure parse → transactional save | `tests/core/test_platforms.py`, `tests/fiverr/test_collect.py` |
| [ADR-0003](0003-explicit-failure-and-captcha-policy.md) | Partly superseded | Failures are never empty successes | `tests/fiverr/test_collect.py`, `tests/upwork/test_fetch.py` |
| [ADR-0004](0004-unified-tests-and-offline-ci.md) | Accepted, runner superseded by 0015 | All tests in `tests/`, offline CI | `tests/guards.py`, `.github/workflows/ci.yml` |
| [ADR-0005](0005-platform-code-layout.md) | Superseded by 0006 | One code layout for every site | `tests/fiverr/test_layout.py` |
| [ADR-0006](0006-layout-for-editing.md) | Accepted | One module per page kind, a registry, real samples; raw pages not kept | `tests/core/test_entity_contract.py`, `tests/fiverr/test_layout.py` |
| [ADR-0007](0007-retry-unknown-captcha-outcomes.md) | Superseded by 0008, 0009 | Unknown CAPTCHA outcomes are ordinary errors | `tests/fiverr/test_collect.py` |
| [ADR-0008](0008-one-retry-rule.md) | Accepted | One retry rule: 1 min … 1 day, then given up; 404/410 final | `tests/fiverr/test_collect.py` |
| [ADR-0009](0009-captcha-belongs-to-the-gateway.md) | Accepted | CAPTCHA belongs to the gateway | `tests/core/test_gateway.py` |
| [ADR-0010](0010-site-adapters.md) | Accepted, pause scope superseded by 0020 | Three layers: gateway, site adapter, parser | `tests/guards.py`, `tests/core/test_gateway.py` |
| [ADR-0011](0011-one-results-layout.md) | Accepted | One result layout and one collector for every site | `tests/fiverr/test_database.py`, `tests/upwork/test_database.py` |
| [ADR-0012](0012-relational-results.md) | Accepted | Typed tables for every entity, no JSON | `tests/fiverr/test_database.py`, `tests/core/test_entity_map.py` |
| [ADR-0013](0013-freelancehunt-on-the-shared-collector.md) | Accepted | Freelancehunt on the shared collector | `tests/freelancehunt/test_collect.py` |
| [ADR-0014](0014-opentelemetry.md) | Accepted | Telemetry on OpenTelemetry | `tests/core/test_telemetry.py` |
| [ADR-0015](0015-src-layout-and-pytest.md) | Accepted, package layout superseded by 0016 | `src/` layout, installable package, pytest, Ruff, mypy | `tests/core/test_layout.py`, `.github/workflows/ci.yml` |
| [ADR-0016](0016-one-package-per-site.md) | Accepted | The shared collector and one package per site in `src/` | `tests/core/test_layout.py`, `tests/core/test_check_guards.py` |
| [ADR-0017](0017-production-from-main.md) | Accepted | Production runs only commits from `main`, from the run copy `fl-curiosity.run/prod` | `tests/scripts/test_deploy.py`, `tests/scripts/test_deploy_hooks.py` |
| [ADR-0018](0018-media-mode-and-offload.md) | Accepted | Media mode `FL_CURIOSITY_MEDIA` (off, local, cloud); cloud lays files out like the site, notes each in `file_place`, moves them with rclone | `tests/core/test_offload.py`, `tests/fiverr/test_places.py`, `tests/freelancehunt/test_places.py` |
| [ADR-0019](0019-walk-to-a-time-not-a-known-entry.md) | Accepted | A newest-first listing is walked down to a stored publication time, not to a known entry | `tests/core/test_walk.py`, `tests/upwork/test_database.py`, `tests/freelancehunt/test_collect.py` |
| [ADR-0020](0020-one-refused-request-pauses-one-worker.md) | Accepted | An unavailable answer pauses the worker that got it; all of them only when the gateway is away or the site limits everybody | `tests/core/test_gateway.py` |
| [ADR-0021](0021-a-walk-page-joins-the-one-above.md) | Accepted | A page of a walk that does not join the page above is read again, it never ends the walk | `tests/core/test_walk.py`, `tests/upwork/test_database.py` |
| [ADR-0022](0022-a-second-reading-after-a-week.md) | Accepted | An Upwork job page is read a second and last time a week after publication | `tests/upwork/test_database.py` |
| [ADR-0023](0023-a-part-of-a-listing-is-not-the-listing.md) | Accepted | A page naming less than half of a listing's usual total is read again, it never moves the walk | `tests/core/test_walk.py`, `tests/upwork/test_database.py` |

## Rules

1. A new record starts from [0000-template.md](0000-template.md) and gets a row above.
2. Every record has a `## Verification` section naming real tests or guards in backticks;
   `tests/core/test_check_guards.py` fails when a record is not indexed or names a missing file.
