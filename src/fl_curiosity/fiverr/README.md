# Fiverr

One database, `fiverr.sqlite` in the results folder, holds the results, the collector's queue and
the list of downloaded media; the files themselves go to `downloads/fiverr/` beside it. The layout
is shared by every site ([`../storage/`](../storage/__init__.py),
[ADR-0011](../../../docs/adr/0011-one-results-layout.md)).

## Files

| Where | What |
|---|---|
| `collect.py` | Fiverr's rules for the shared collector: seeds, order of kinds, refresh times, what leads where, which media to download |
| `kinds/<kind>.py` | one page kind: its URL test, parsing, `records` (what the page saw, without SQL), the pages it leads to, completeness. Kinds: `directory` (the category directory), `category` (a category's filter counts), `listing` (listing pages and ranks per filter group), `gig`, `seller`, `reviews` (all of a seller's reviews, page by page), `portfolio`. What each writes: [entity map](../../../entity-map/fiverr.md) |
| `kinds/__init__.py` | the registry `ENTITIES`; the contract is [`../collection/kind.py`](../collection/kind.py); samples in `tests/fixtures/fiverr/samples/` |
| `db/schema.sql`, `db/core.py`, `db/rules.py` | Fiverr's tables with a comment on every column; integrity rules and completeness checks |
| `fetch.py` | the site adapter ([ADR-0010](../../../docs/adr/0010-site-adapters.md)): `get(url)` is a page through the gateway, `media(url)` a CDN file in 8 MB ranges |
| `parsing/page.py`, `parsing/portfolio.py` | the shared decoder of Fiverr's embedded JSON and the gig, listing and portfolio models |
| `parser.py`, `urls.py` | the legacy `parse(body, url, kind)` entry point (ADR-0002); every URL rule |

## Database

Every fact has a typed column ([ADR-0012](../../../docs/adr/0012-relational-results.md)); the meaning
of each column is in `db/schema.sql`. Money is in cents, times are ISO 8601 UTC, `NULL` means the
page did not say.

| Entity | Tables | Lists of a version |
|---|---|---|
| seller | `seller` (username), `seller_version` | `seller_language`, `seller_skill`, `seller_certification`, `seller_education`, `seller_work_experience`, `seller_gig` |
| gig | `gig` (gig_id), `gig_version` | `gig_package`, `gig_package_feature`, `gig_tag`, `gig_faq`, `gig_attribute`, `gig_media` |
| review | `review` (review id), `review_version` | — |
| portfolio project | `portfolio_project` (project id), `portfolio_project_version` | `portfolio_item`, `portfolio_industry` |
| listing page | `listing_page` (URL with filters and page number), `listing_page_version` | `listing_page_gig` (rank, gig) |

Lookups: `category`, `subcategory`, `nested_subcategory` (their ids overlap, so the tables are
apart), `skill`, `tag`, `industry`. Reviews are written only from the seller reviews API, not from
a gig page. `X_current` gives one row per id with its current version:

```sql
SELECT g.gig_id, g.title, g.rating, g.ratings_count, g.min_price_cents, s.level, s.country_code
FROM gig_current g LEFT JOIN seller_current s ON s.username = g.seller_username
WHERE g.subcategory_id = 99 ORDER BY g.ratings_count DESC;
```

An entity known only by its id (a gig on a listing card) is in `X_current` with a NULL
`version_id` until its own page is read.

## Collector

```bash
fl-curiosity collect fiverr --workers 4 --media-workers 2
```

Options: `--db`, `--files` (media, default `downloads/fiverr` beside the database), `--directory`
(default `data/fiverr/collect`: `incidents/`, `status.json`), `--workers`, `--media-workers`,
`--max-requests N` (a probe: stops after N requests or when idle).

- Collection starts at `/categories`; `kinds/directory.py` leads to every category page, and
  `kinds/category.py` queues — by the site's own counts — only those seller filters
  (`seller_language` uk/ru, `seller_location` UA/RU/BY, two sorts `rating` and `new`) that have
  gigs. A listing leads to its next page and its gigs, a gig to its seller and portfolio, a seller
  to their gigs and reviews (the next reviews page while every review on the page is new).
- Refresh: listings daily; directory, gigs, sellers and reviews weekly; portfolios monthly; files
  never. Detail pages are taken before listings; media has its own workers.
- Media: one best variant of each gallery slide, work sample, seller video and portfolio project
  (`videoSrc`, `mediaUrl`, `media.original`, `src`, `media.medium`), downloaded in 8 MB `Range`
  requests to `downloads/fiverr/<sha256>.<ext>` and recorded in `files`.

A new page kind: copy the closest module in `kinds/`, change parsing and `records`, add the URL
rule to `urls.py` and a line to `ENTITIES`. When the site changes: incident → sample
(`samples --from-incident`) → parser fix → `samples --refresh`.
