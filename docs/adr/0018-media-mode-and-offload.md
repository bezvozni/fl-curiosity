# ADR-0018: Media mode is one setting; cloud mode lays files out like the site in rclone storage

- **Status:** Accepted
- **Date:** 2026-12-10
- **Decided by:** the maintainer (Ars), in the headless project thread, 2026-12-10

## Context

On 2026-12-10 the collectors had downloaded 112 GB of media in three days (Fiverr 49 GB,
Freelancehunt 63 GB), with about 52 GB left on the disk. Fiverr was only 6-7 % downloaded:
the rest would take about 720 GB more. Video and audio of about 5 MB a file are 90 % of it.
The maintainer chose to keep the media on their Google Drive (5 TB) and asked to be able to switch
what happens to media by hand, without an agent.

## Decision

- One environment variable, `FL_CURIOSITY_MEDIA`, that the start script outside the repository
  gives every collector: `off` (no media worker; media tasks wait in the queue and are not lost),
  `local` (the default: files stay in the files folder) or `cloud`.
- In `cloud` mode `FL_CURIOSITY_OFFLOAD` names an rclone destination; every hour the collector
  (`collector/offload.py`, a thread beside the integrity check) takes the complete files older
  than 15 minutes from its files folder and, batch after batch of 2000 until none is left,
  1. places each one: the site's `places` (`<site>/db/places.py`) names the entity that links
     the file's URL, and the file gets a readable path laid out like the site, e.g.
     `<seller>/gigs/<gig-slug>-<gig_id>/NN-<name>-<sha8>.<ext>` (a file no entity names:
     `_unlinked/<sha256>.<ext>`); the row is written first, location `outbox`;
  2. renames it to `<files>/outbox/<path>`;
  3. uploads the outbox with `rclone move`; each file gone from the outbox becomes `cloud`.
  Each step is safe to repeat after a crash: a placed file keeps its path.
- Where a file is lives in the database, so a machine links an entity to its file without
  guessing: `file_place` (one row per content hash: location `local` / `outbox` / `cloud`,
  path, remote, size, time) and the view `file_location` (every downloaded URL, its location
  and path). The entity tables keep the URL (`gig_media.url`, `portfolio_item.media_url`,
  `seller_version.profile_image_url`, `work_media.url`, `project_attachment.url`), indexed.
- One copy of each file: the files are keyed by content hash, a file is placed once, and the
  same content downloaded again under another URL goes to the same path (rclone then has
  nothing new to upload). A path is at most 240 characters with the site folder.
- The files downloaded before cloud mode (112 GB on 2026-12-10) are placed and moved by the
  first runs, the same way; there is no separate pass.
- rclone reads its own configuration (`RCLONE_CONFIG`, a file outside the repository); the
  collector never sees a credential. `FL_CURIOSITY_RCLONE` names the program when it is not on
  `PATH`.
- Uploading the maintainer's own files is not access to a collected site, so it does not go
  through the request gateway (ADR-0010 is about sites).
- A failed upload is a trouble in the collector folder and the next try in an hour; it never
  stops collection. A wrong mode, or `cloud` without a destination, stops the collector at start.

## Alternatives

- A separate scheduled task with `rclone move`: works, but the maintainer wanted it as a
  function of the collector, with one switch.
- Google Drive for desktop: not installed; in mirror mode it keeps a full local copy, in stream
  mode its cache sits on C:, which has 23 GB free.
- A column in `files`: needs a new layout and an upgrade of every result database; a new table
  and view are created in place by `prepare`. `files` is keyed by URL, so one row per content
  hash (`file_place`) is also what keeps one copy of a file.
- Upload under the hash names (`<sha256>.<ext>`): simpler, but nobody can find a seller's
  files on the Drive by hand.

## Consequences

- **Pros:** the disk holds about an hour of downloads; the maintainer switches modes by editing
  one line and restarting the collectors task.
- **Trade-offs:** a later reader of a moved file gets it from the remote (`file_location.path`);
  the upload speed of the line bounds how fast the buffer empties (Google allows 750 GB of
  uploads a day).
- An "images only" mode is not part of this decision: the file type is known only from the
  answer, so it needs its own change.

## Verification

- `tests/core/test_offload.py` — the modes and their refusals; only complete old files move;
  files are placed by the site's layout, `_unlinked` otherwise, one copy per content; the
  backlog goes in batches; a failed upload is noted, retried, and is a trouble, not a stop; a
  path is never over the limit; one content under two extensions is placed once; files
  uploaded before a stop are marked `cloud` next run; a file that cannot be renamed does not
  hold back the rest; `off` starts no media worker.
- `tests/fiverr/test_places.py`, `tests/freelancehunt/test_places.py` — the layout of each
  site and `file_location` for every URL.
