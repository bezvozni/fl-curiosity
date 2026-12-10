# ADR-0018: Media mode is one setting, and cloud mode moves files to rclone storage

- **Status:** Accepted
- **Date:** 2026-12-10
- **Decided by:** the maintainer (Ars), in the headless project thread, 2026-12-10

## Context

On 2026-12-10 the collectors had downloaded 112 GB of media in three days (Fiverr 49 GB,
Freelancehunt 63 GB), with about 52 GB left on the disk. Fiverr was only 6-7 % downloaded:
the rest would take about 720 GB more. Video and audio of about 5 MB a file are 90 % of it.
The maintainer chose to keep the media on his Google Drive (5 TB) and asked that he can switch
what happens to media by hand, without an agent.

## Decision

- One environment variable, `FL_CURIOSITY_MEDIA`, that the start script outside the repository
  gives every collector: `off` (no media worker; media tasks wait in the queue and are not lost),
  `local` (the default: files stay in the files folder) or `cloud`.
- In `cloud` mode `FL_CURIOSITY_OFFLOAD` names an rclone destination; every hour the collector
  (`collector/offload.py`, a thread beside the integrity check) moves the complete files older
  than 15 minutes from its files folder to `<destination>/<site>` with `rclone move`, and notes
  each moved file in the `offloaded` table (name, destination, size, time). The local files
  folder becomes a buffer.
- The `files` row of a moved file stays. The queue, not the file on disk, decides that a URL is
  never downloaded again, so a moved file is not fetched again.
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
  is created in place by `prepare`.

## Consequences

- **Pros:** the disk holds about an hour of downloads; the maintainer switches modes by editing
  one line and restarting the collectors task.
- **Trade-offs:** a later reader of a moved file gets it from the remote (`offloaded.remote`);
  the upload speed of the line bounds how fast the buffer empties (Google allows 750 GB of
  uploads a day).
- An "images only" mode is not part of this decision: the file type is known only from the
  answer, so it needs its own change.

## Verification

- `tests/core/test_offload.py` — the modes and their refusals, only complete old files move,
  moved files are noted and kept in `files`, a failed upload is a trouble and not a stop, `off`
  starts no media worker.
