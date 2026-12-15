# fl-curiosity

[![CI](https://github.com/bezvozni/fl-curiosity/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/bezvozni/fl-curiosity/actions/workflows/ci.yml)
[![ADRs](https://img.shields.io/badge/ADRs-18-blue)](docs/adr/README.md)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Collectors of public freelance-marketplace data — **Fiverr**, **Upwork** and **Freelancehunt** —
into relational SQLite databases that people and SQL agents can query to study demand.

| Site | What is collected | Details |
|---|---|---|
| Fiverr | every category with seller filters, listings, gigs, sellers, all reviews, portfolios, media | [fiverr/README.md](src/fiverr/README.md) |
| Upwork | every new job: the newest-jobs page, partitioned searches, each job page once | [upwork/README.md](src/upwork/README.md) |
| Freelancehunt | the projects API feed, project pages with bids, profiles, reviews, portfolio works | [freelancehunt/README.md](src/freelancehunt/README.md) |

The collectors fetch pages only through a separate **request gateway** service (sessions,
protection, CAPTCHA, pacing); this repository contains no network-evasion code. See
[Responsible use](#responsible-use).

## Architecture

Three layers ([ADR-0010](docs/adr/0010-site-adapters.md)):

1. **Request gateway** — an external HTTP service that owns the network: sessions, retries,
   CAPTCHA, pauses. Only [`collector/gateway.py`](src/collector/gateway.py) talks to it.
2. **Site adapter** — `<site>/fetch.py`: hosts, APIs, request headers, file downloads; it
   exposes `get(url) -> Response`.
3. **Parsing and storage** — pure parsers, the collector and the databases never open the
   network (enforced by the `network_outside_gateway` guard in [`tests/guards.py`](tests/guards.py)).

Each kind of page is one module `<site>/kinds/<kind>.py` that ends with
`KIND = Kind(...)` ([`collector/kind.py`](src/collector/kind.py)): which URLs it
matches, a pure `parse(body, url)`, `records(data)` — what the page saw, without SQL — the pages
it leads to, and whether it is complete. A new page kind is a new module plus one line in the
site's `kinds/__init__.py`; a new field is a column in `<site>/db/schema.sql` and a line in
`records`. Entity maps ([`entity-map/`](entity-map/)) are generated from the code.

```
src/
├── collector/          what every site shares (ADR-0016)
│   ├── kind.py  site.py         the contract of a page kind, what differs between sites
│   ├── workers.py  pages.py     queue workers, saving pages, self-recovery
│   ├── incidents.py             debug files of failed pages
│   ├── storage/                 result databases: shared tables, versioned entities, the
│   │                            queue and retry rule, integrity rules and reports
│   ├── gateway.py               the only network client (the request gateway's API)
│   ├── files.py                 chunked file downloads through a site adapter
│   ├── telemetry.py             OpenTelemetry traces, metrics and logs
│   ├── cli.py  launcher.py      the fl-curiosity command
│   ├── report.py                morning report: growth, freshness, problems (no requests)
│   ├── samples.py               real saved pages as test samples
│   └── entity_map.py            generates entity-map/<site>.md from the code
└── fiverr/  upwork/  freelancehunt/   one package per site
    ├── fetch.py        site adapter
    ├── urls.py         URL rules
    ├── kinds/          one module per page kind
    ├── db/             schema.sql (every column commented), integrity rules
    └── collect.py      seeds, order of kinds, refresh times, what leads where
```

The result databases are not here: they live outside the repository (see
[Where data goes](#where-data-goes)).

### Data model

One database per site ([ADR-0011](docs/adr/0011-one-results-layout.md),
[ADR-0012](docs/adr/0012-relational-results.md)). Every fact has a typed column; there is no JSON
storage:

- an entity (gig, seller, job …) is a table `X` keyed by the site's id plus `X_version` with one
  row per *changed* observation; an unchanged page only moves `last_seen_at`;
- lists of a version (packages, skills, tags …) are tables keyed by `version_id`; lookups
  (categories, skills, countries) are upserted by key; foreign keys are enforced;
- `X_current` is a view with the current version of every entity;
- `queue` holds every page URL once; `files` the downloaded media; `unmapped_field` names
  fields a page had but no column takes, so the parser can learn them.

Money is integer cents with a currency code; times are ISO 8601 UTC. There are no migrations:
a new layout starts from an empty database.

### Failures and data integrity

Unexpected pages are normal on the network. A page that fails is written to `incidents/` (URL,
status, headers, body) and retried after 1 min, 5 min, 30 min, 2 h and 1 day, then given up;
404/410 are final at once ([ADR-0008](docs/adr/0008-one-retry-rule.md)). Raw pages are not kept:
what is needed is extracted at once, and a missing field is fixed in the parser.

Each site declares integrity rules (`<site>/db/rules.py`), installed as triggers: a row that
cannot be right (an open job without a title, a rating outside 0..5, a negative price) is not
written, its page becomes an incident and collection goes on. Every 6 hours the collector writes
`integrity.json` — what is broken (SQLite integrity, keys, rule violations) and what is missing
(columns nobody fills, unmapped fields, given-up pages, site completeness checks).

## Installation

Python 3.11 or newer.

```bash
pip install -e ".[telemetry,media]"   # runtime; add "dev" for the tools below
```

The collectors need a running request gateway (default `http://127.0.0.1:18890`, set
`REQUEST_GATEWAY_URL` to change it).

## Usage

```bash
fl-curiosity collect fiverr             # run until killed; resumes its queue after a restart
fl-curiosity collect upwork --workers 8
fl-curiosity collect freelancehunt --max-requests 20   # a bounded probe
fl-curiosity integrity --platform upwork               # check a database
fl-curiosity --module collector.report --hours 12   # morning report
fl-curiosity --module collector.stop upwork          # kill a collector's process tree
```

`python run.py <command>` does the same from a checkout that is not installed. Collector options:
`--db`, `--directory`, `--workers`, `--max-requests`, and for sites with files `--files`,
`--media-workers`.

### Where data goes

| What | Default | Override |
|---|---|---|
| Result databases `<site>.sqlite`, downloads `downloads/<site>/` | the parent folder of the checkout's workspace | `FL_CURIOSITY_RESULTS_DIR` |
| Incidents, heartbeat `status.json`, `integrity.json` | `data/<site>/collect/` in the checkout | `FL_CURIOSITY_DATA_DIR` |

A test instance keeps its data apart from the main one
([docs/main-and-test-versions.md](docs/main-and-test-versions.md)).

### Media mode

What the collectors do with media files is one setting, switched by hand
([ADR-0018](docs/adr/0018-media-mode-and-offload.md)). Set it in the start script that runs
the collectors (outside the repository), then restart the collectors:

| `FL_CURIOSITY_MEDIA` | What happens |
|---|---|
| `off` | No file is downloaded. Media tasks wait in the queue and are downloaded when the mode changes. |
| `local` (default) | Files stay in `downloads/<site>/` as `<sha256>.<ext>`. |
| `cloud` | Files are downloaded to `downloads/<site>/`; every hour the ones older than 15 minutes are given readable paths and move to `FL_CURIOSITY_OFFLOAD/<site>` with rclone. The first run moves everything downloaded before, in batches. A failed upload is tried again after 5 minutes (doubling up to an hour), and the wait ends at once when the machine wakes from sleep. |

`cloud` also needs `FL_CURIOSITY_OFFLOAD` (an rclone destination, e.g.
`gdrive:earnings/fl-curiosity/downloads`) and `RCLONE_CONFIG` (rclone's configuration file,
outside the repository); `FL_CURIOSITY_RCLONE` names `rclone.exe` when it is not on `PATH`.
A failed upload is retried an hour later and never stops collection.

In the cloud the files are laid out like the site, one copy of each file:

```
fiverr/<seller>/gigs/<gig-slug>-<gig_id>/NN-<name>-<sha8>.<ext>
fiverr/<seller>/portfolio/<project-title>-<project_id>/NN-<name>-<sha8>.<ext>
fiverr/<seller>/profile/NN-<name>-<sha8>.<ext>
freelancehunt/<login>/works/<work-title>-<work_id>/NN-<name>-<sha8>.<ext>
freelancehunt/projects/<project-title>-<project_id>/NN-<name>-<sha8>.<ext>
<site>/_unlinked/<sha256>.<ext>          a file no entity names
```

Paths are at most 240 characters. Before upload a file is renamed to
`downloads/<site>/outbox/<path>`. The database says where every file is: `file_place` (one row
per file: `local`, `outbox` or `cloud`, its path and remote) and the view `file_location`, which
gives every downloaded URL its file. Join it with the URL column of `gig_media`,
`portfolio_item`, `seller_version`, `work_media` or `project_attachment`:

```sql
SELECT m.position, l.location, l.path
FROM gig_media AS m JOIN file_location AS l ON l.url = m.url
WHERE m.version_id = (SELECT current_version_id FROM gig WHERE gig_id = 123);
```

#### Switching the mode

The mode belongs to the machine, not to the code: keep it as one line in the start script in
the private folder beside the run copy (`<repo>.private`), for example
`$media = 'cloud'   # off | local | cloud`, which the script passes as `FL_CURIOSITY_MEDIA`.
To switch, change that word, stop the Fiverr and Freelancehunt collectors
(`fl-curiosity --module collector.stop fiverr`, the same with `freelancehunt`) and run the
start script again; the collector log says `media <mode>` at start. For `cloud`, first check the
remote with `rclone lsd <remote>:` (`rclone config`, Google Drive scope `drive.file`; the owner
signs in to Google).

Give the Google Drive remote its own OAuth client (rclone's guide "Making your own client_id"):
with the client_id rclone shares with all its users Google refuses many requests
(`403 rateLimitExceeded`), and 20 files took 6 minutes (issue #22). With its own client the
limit is the machine's upload link (about 1 MB/s on the owner's PC). The collector log shows
each batch and an rclone stats line every minute (`<site> rclone: ...`); Grafana shows
`parser.files.offloaded` and `parser.files.outbox`.

### Deploying

Production runs only commits from `main`, from a run copy detached at that commit
([ADR-0017](docs/adr/0017-production-from-main.md)):

```bash
python scripts/deploy.py --config deploy.json --init      # once: create the run copy
python scripts/deploy.py --config deploy.json --dry-run   # checks only
python scripts/deploy.py --config deploy.json             # deploy origin/main
python scripts/deploy.py --config deploy.json --sha SHA   # roll back to a commit from main
```

`deploy.json` lives outside the repository ([scripts/deploy.example.json](scripts/deploy.example.json));
its hooks are `scripts/deploy_hooks.py restart` and `health`.

### Telemetry

Run a collector under `opentelemetry-instrument` to export traces, metrics and logs over OTLP;
without it every telemetry call is a no-op. Signals and attributes: [MONITORING.md](MONITORING.md).

## Development

```bash
pip install -e ".[dev]"
black --check . && ruff check . && mypy   # format, lint, types
pytest                                    # offline tests: guards, contracts, real samples
```

CI runs the same on every pull request. Architecture decisions are in
[docs/adr/](docs/adr/README.md); each names the tests that enforce it. To add a real page as a
test sample: `fl-curiosity --module collector.samples --help`.

## Responsible use

This project reads public pages at a modest pace through a gateway that applies per-site pauses.
Before running it, check each site's terms of service and robots rules, the laws that apply to
you (including data-protection law for personal data), and keep the collected data private.
The authors are not affiliated with Fiverr, Upwork or Freelancehunt.

## License

[MIT](LICENSE). Contributions: [CONTRIBUTING.md](CONTRIBUTING.md); security reports: [SECURITY.md](SECURITY.md).
