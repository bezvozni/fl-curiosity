# Upwork

Every new Upwork job, collected with HTTP requests through the gateway into `upwork.sqlite`
(results and queue together, the shared layout of [`collector/storage/`](../collector/storage/__init__.py)).
Upwork has no public client profile, and the guest view of a job page leaves the client's id
empty, so client facts are the `client_*` columns of the job version at the time it was read.

## Files

| File | What it does |
|---|---|
| `kinds/head.py` | the newest jobs of all Upwork (`/nx/search/jobs/?sort=recency`): every page of that search, taken first; page 1 on a floating pause from the median gap between new jobs |
| `kinds/search.py` | a search page: cards (HTML and server state), the next page, and partitions (`splits`) of a search the site cuts short of its own total |
| `kinds/job.py` | a job page: JSON-LD, visible text, server details; closed and private jobs |
| `fields.py`, `nuxt.py`, `countries.py` | money, contract terms and client facts shared by cards and jobs; the Nuxt server state without running JavaScript; country names |
| `urls.py`, `fetch.py` | URL rules; the site adapter ([ADR-0010](../../docs/adr/0010-site-adapters.md)) |
| `db/schema.sql`, `db/core.py`, `db/rules.py` | Upwork's tables with a comment on every column; integrity rules |
| `collect.py` | Upwork's rules for the shared collector |
| `discrepancies.py` | where a card and its job page disagree |

## Database

- `job` and `job_version`: a job page by Upwork's id (`~0…`): terms, budget in cents, level,
  category, activity (proposals, interviews, invites), client facts and requirements. A job page
  is read twice, the second time a week after publication; a closed or private job is a version with `availability` `no_longer_available` (also when
  Upwork sends the address of a removed job to a topic page) or `private`.
- Lists of a version: `job_skill`, `job_segment`, `job_tool`, `job_allowed_country`,
  `job_requirement` (countries, languages, time zones the client prefers), `job_deliverable`.
- `job_similar`, `similar_job`: the jobs a job page shows as similar; their pages are not read for it.
- Lookups: `category`, `skill`. `job_card`: the first card of a job in a search, written once.
- `job_brief`, `job_brief_skill`: the description and skills a search shows, written once. For a
  private listing (about every eighth job) they are all there is: its page shows a visitor nothing.

```sql
SELECT job_id, title, contract_type, budget_cents, hourly_min_cents, experience_level,
       proposals, client_country, client_spent_cents, published_at
FROM job_current WHERE availability = 'available' ORDER BY published_at DESC;

-- Private listings, from the search alone.
SELECT job_id, c.title, b.description, c.budget_cents, c.published_at
FROM job_current j JOIN job_card c USING (job_id) JOIN job_brief b USING (job_id)
WHERE j.availability = 'private' ORDER BY c.published_at DESC;
```

## Collection rules (`collect.py`)

- Order: the newest jobs search (all its pages), then job pages, then other searches; within a kind a page never
  collected goes before refreshes.
- A search page queues the page of every new job. Every search is walked from its first page down
  to the publication time its last finished walk covered, known jobs or not
  ([ADR-0019](../../docs/adr/0019-walk-to-a-time-not-a-known-entry.md)): after the computer was off,
  also in the middle of catching up, no gap is left. The first walk of a search goes down to
  `COLLECT_FROM`. What is caught up is in the table `walk`:
  `covered_at` per search, `since_at` and `next_url` of a walk still running. Upwork
  sometimes answers with a page of an older listing or of a small part of it (`total` tells); it is read
  again and does not end the walk ([ADR-0021](../../docs/adr/0021-a-walk-page-joins-the-one-above.md),
  [ADR-0023](../../docs/adr/0023-a-part-of-a-listing-is-not-the-listing.md)).
- A search the site cuts short (or with more than 500 pages) queues partitions by category,
  subcategory and the site's filters; the first page of every search is re-read daily.
- A job page is read when the job is new and once more a week after publication
  ([ADR-0022](../../docs/adr/0022-a-second-reading-after-a-week.md)); the view `job_outcome` puts the two side by side.

```bash
fl-curiosity collect upwork --workers 8
```

Options: `--db`, `--directory` (default `data/upwork/collect`), `--workers`, `--max-requests N`.
There are no network options: routes, sessions, protection and pauses are the gateway's work.
