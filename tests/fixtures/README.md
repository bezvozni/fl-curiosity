# Test fixtures

Saved pages from Fiverr, Upwork and Freelancehunt that the parsers are tested against.
`*/samples/` holds one sample per entity kind (see `src/fl_curiosity/samples.py`).

The pages are real captures with the people in them pseudonymized: logins and usernames
became `userNNN`, personal names `Person NNN` / `Персона NNN`, first names inside review
and bid texts were swapped for other names, and profile photo URLs point to
`.../anonymous.png`. Site ids (gig, project and job ids) were kept, because parsers and
links depend on them.

Before adding a new sample, do the same: replace every login, personal name and profile
photo in the page body, the URL and the expected result, then run
`python -m fl_curiosity --module fl_curiosity.samples --platform <site> --check`.
