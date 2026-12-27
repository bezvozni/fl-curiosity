# Freelancehunt

Collected into `freelancehunt.sqlite` by the shared collector
([ADR-0013](../../docs/adr/0013-freelancehunt-on-the-shared-collector.md)), with the same layout as
Fiverr and Upwork ([ADR-0012](../../docs/adr/0012-relational-results.md)).

| File | What it does |
|---|---|
| `collect.py` | `Site`: kinds, order, refresh times, which files to download |
| `kinds/feed.py` | the `v2/projects` API feed (50 per page): projects, skills, tags, statuses, bid counts over time, a summary of the employer |
| `kinds/project.py` | a project page: views, attachments, bids |
| `kinds/employer.py`, `kinds/freelancer.py` | profiles: figures, grades, skills, specialisations, languages, works |
| `kinds/reviews.py` | a profile's reviews (the `dofetchreviews` JSON, page by page) |
| `kinds/work.py` | a portfolio work and its files (images, video, YouTube links) |
| `fields.py`, `urls.py` | field parsing (money in cents with a currency, UTC times) and addresses |
| `db/schema.sql`, `db/core.py`, `db/rules.py` | the schema, commented for SQL agents; integrity rules |
| `fetch.py` | the site adapter: XHR headers for reviews, host checks, files in 8 MB ranges |

Refresh: feed page 1 every minute, other pages hourly; an open project every 6 h, a closed one
never; profiles and reviews weekly; works monthly. Attachment and portfolio files go to
`downloads/freelancehunt/`.

After the computer was off, the whole feed is read again page by page, known projects or not; a
feed page given up or gone starts again when the page before names it. The feed lists only open
projects: one opened and closed while the collector was off is not in it.

Incompleteness is explicit: a guest does not see every bid (`project_page_version.bids_shown`
against `bids_count`), YouTube videos are not downloaded (their links stay in `work_media`).
