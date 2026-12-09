# ADR-0017: Production runs only commits from main, from a run copy

- **Status:** Accepted
- **Date:** 2026-12-09
- **Decided by:** the maintainer (Ars), for every repository of the workspace (agentic-carousel
  decision C-015, issue bezvozni/agentic-carousel#64); applied here by issue #11

## Context

On 2026-12-09 the collectors ran from a checkout detached at a commit of the history that had
just been rewritten: nobody could tell from GitHub which code was in production, and the
checkout agents worked in was the one the scheduled task started.

## Decision

- The collectors run from a run copy `fl-curiosity.run/prod`: a worktree detached at a commit
  that is an ancestor of `origin/main`. There is no `prod` branch and no automatic deploy.
- Data, state, queues, logs and result databases live outside the run copy
  (`FL_CURIOSITY_DATA_DIR`, `FL_CURIOSITY_RESULTS_DIR`), so changing the commit never touches
  them.
- Deploying is `scripts/deploy.py`, copied verbatim from the carousel template: it refuses a
  dirty run copy, a branch, or a commit that is not in `origin/main`, then runs the project
  hooks (`install`, `restart`, `health` from `scripts/deploy_hooks.py`) and records the SHA in
  a journal outside the run copy. `health` also requires that every collector's launch after
  the restart (`instances.jsonl`) ran the deployed commit. The scheduled task starts
  the collectors in its own environment, so the start script (outside the repository) sets
  `service.version` to the full SHA of the run copy (`git rev-parse HEAD`).
- Rollback: deploy the previous SHA from `main`, then revert the bad commit in `main` by a PR.
- The machine paths live in `deploy.json` outside the repository
  ([scripts/deploy.example.json](../../scripts/deploy.example.json)).

## Alternatives

- A `prod` branch: a second truth about production that drifts from `main`.
- Deploy on merge: production is on the maintainer's machine, and he starts it himself.
- Run from the main copy: agents update it and keep their worktrees next to it.

## Consequences

- **Pros:** the production commit is always one that passed CI in `main`; rollback is one
  command; data survives any checkout.
- **Trade-offs:** the scheduled task and `deploy.json` carry machine paths outside the
  repository; `deploy.py` stays byte-identical to the template (Black skips it).

## Verification

- `tests/scripts/test_deploy.py` — refusals (dirty copy, branch, commit not in main), the
  journal outside the run copy, rollback, `service.version` passed to the hooks.
- `tests/scripts/test_deploy_hooks.py` — restart stops collectors only by fresh receipts and
  runs the task; health waits for new receipts from processes not seen before the restart
  and for launches of the deployed commit.
