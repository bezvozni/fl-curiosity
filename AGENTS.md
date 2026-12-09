# Agent instructions

Rules for coding agents (and people) changing this repository. Setup, checks and the
contribution flow are in [CONTRIBUTING.md](CONTRIBUTING.md); architecture decisions are in
[docs/adr/](docs/adr/README.md).

## Architecture

- Three layers ([ADR-0010](docs/adr/0010-site-adapters.md)). Only `gateway.py` talks to the
  network; the request gateway owns protection, CAPTCHA, sessions, routes and pauses.
  Site specifics (URLs, APIs, headers, media download) live in the adapter
  `<site>/fetch.py` with `get(url) -> Response`. Parsers, collectors and storage never open
  the network (guard `network_outside_gateway`).
- Stages: fetch a response, parse it with a pure function, save it in one transaction.
  Re-parsing a saved page never opens the network.
- Each entity kind is one module in `<site>/kinds/` implementing the `Kind` contract
  ([ADR-0006](docs/adr/0006-layout-for-editing.md)), with a real page as a sample in
  `tests/fixtures/<site>/samples/`.
- Result databases are relational: typed columns, lists in their own tables, links by keys,
  no JSON as the main storage. Rows are keyed by the site's natural ids; a new version is
  written only when the content changed.
- Unexpected pages are normal on the network. One general rule applies: keep everything
  needed for debugging (incident report), retry with pauses, then mark the page as given up
  and move on. Do not add special cases for single pages.
- An access error, an unknown schema or a missing endpoint is never a successful empty
  result. Completeness of a page, an entity, media and a catalogue is recorded explicitly.
- Keep native fields, zero values, positions, ids and provenance. Prefer structured JSON
  from the page; HTML fills what JSON lacks. Decoding JSON never executes JavaScript.

## Code style

- Python 3.11+, Black 26.10.1, Ruff and mypy as configured in `pyproject.toml`; lines up to
  100 characters. Do not reformat fixtures or state.
- Plain multi-line blocks, one statement per line, clear names. The same responsibility has
  the same name everywhere. Shared behaviour is fixed in its owner, never duplicated.
- Keep comments, public interfaces and important reasons when moving code. Separate
  formatting from behaviour changes.
- The README describes shared commands and layout; each site's README its specifics.

## Changes

- One change: one issue, one branch from fresh `main`, one pull request that closes the
  issue. Review fixes stay in the same branch. Never commit to `main` directly.
- Branch name: `<agent>/<N>/<issue>-<change>`, e.g. `claude/4/164-anonymize-samples`.
- Every commit carries the trailers `Harness:`, `Model:`, `Effort:`, `Role:` (and
  `Session:` for agents); every PR the matching labels. CI checks them.
- Work in your own worktree; do not push to or edit another writer's branch.
- Check the changed path against real saved pages; full acceptance is `pytest`.
- Keep state and temporary files in `data/` (git-ignored). Result databases live outside the
  repository (`FL_CURIOSITY_RESULTS_DIR`); guard `result_db_in_repo` enforces it.
- Never commit secrets, credentials or personal data. Pseudonymize people in new samples
  ([tests/fixtures/README.md](tests/fixtures/README.md)).

## Monitoring data

The collector owns the meaning of the telemetry it emits; a monitor only displays it
([MONITORING.md](MONITORING.md)). Distinguish unknown, zero and empty. Send only bounded,
public projections of URLs and context: no raw responses, exceptions, credentials or solver
payloads. A failing telemetry exporter never changes collection results.

## Workflow

Read and follow [.github/AGENT_WORKFLOW.md](.github/AGENT_WORKFLOW.md) for every coding task.
Instructions that apply only to the maintainer's machine are kept outside this repository, in
`private/fl-curiosity.AGENTS.md` of the project folder that holds the checkouts: on that machine,
also read it when it exists. The cloud does not see it.
