"""Black box: worker pool, job queue, Hub HTTP session, pacing per IP, file downloads, error triage.

The readable layers (runs, shot, fetch, parsing, db, urls) call into here; nothing here is needed
to understand what is collected or how it is stored."""
