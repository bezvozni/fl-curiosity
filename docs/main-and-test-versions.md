# Main and test versions

The main version collects; a test version tries a change beside it. A git worktree separates
only the code; `instance.py` separates data folders, databases and telemetry labels.

## How a launch names itself

Before any parser code runs, every launch decides:

| What | From |
|---|---|
| Role | `FL_CURIOSITY_ROLE=main` (default) or `test` |
| Test version name | `FL_CURIOSITY_INSTANCE`, e.g. `fh-order`; the main version is always `main` |
| Branch, commit, uncommitted changes | `git` of the folder the code runs from |
| Launch id | new for every launch; child processes inherit it |

The launch appends a line to `instances.jsonl` in its data folder. Requests to the gateway carry
the header `X-FL-Curiosity-Instance: test/fh-order/<id>`; telemetry marks a test version with
`deployment.environment.name=test`.

## Where data goes

| Version | Service data | Result databases |
|---|---|---|
| Main | `data/` beside the code, or `FL_CURIOSITY_DATA_DIR` | the workspace root, or `FL_CURIOSITY_RESULTS_DIR` |
| Test | `~/fl-curiosity-test/<name>` (`FL_CURIOSITY_TEST_HOME`), or `FL_CURIOSITY_DATA_DIR` | the same folder, or `FL_CURIOSITY_RESULTS_DIR` |

The folder carries `instance.json` with its role. A test version refuses the main version's folder
and an unmarked folder that already holds data (such as the workspace root with databases); the
main version refuses a test folder. Databases check the nearest marker above them, so an explicit
`--db` cannot cross over either. The main version marks only its `data/` folder.

## Commands

```bash
FL_CURIOSITY_ROLE=test FL_CURIOSITY_INSTANCE=fh-order python run.py --module fl_curiosity.instance show
FL_CURIOSITY_ROLE=test FL_CURIOSITY_INSTANCE=fh-order python run.py collect freelancehunt --max-requests 20
```
