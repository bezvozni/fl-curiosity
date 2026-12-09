# Contributing

## Setup and checks

```bash
pip install -e ".[dev]"
black --check . && ruff check . && mypy
pytest
```

All tests are offline: they parse saved pages in `tests/fixtures/` and write to temporary
databases. Nothing in the suite opens the network.

## How changes are made

- One change, one issue, one branch, one pull request against `main`.
  Fixes asked for in review go to the same branch.
- Keep the layers apart: only `collector/gateway.py` talks to the network, `<site>/fetch.py` holds
  site specifics, parsers in `<site>/kinds/` are pure functions
  ([ADR-0010](docs/adr/0010-site-adapters.md)).
- A new page shape is fixed through a sample: save the page with
  `python -m collector --module collector.samples`, fix the parser, refresh the sample
  and review the diff. Pseudonymize people in a new sample first
  ([tests/fixtures/README.md](tests/fixtures/README.md)).
- Result databases stay relational: typed columns, lists in their own tables, no JSON
  blobs as the main storage.
- Record a consequential decision as an ADR in [docs/adr/](docs/adr/README.md).

## Commit and pull request marks

The `Labels and commit marks` check requires every commit message to carry trailer lines
`Harness:`, `Model:`, `Effort:` and `Role:` (for a human commit, for example
`Harness: none`, `Model: none`, `Effort: n/a`, `Role: author`), and every pull request to
carry the matching `role:`, `harness:`, `model:` and `effort:` labels.
