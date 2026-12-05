"""Fiverr: find gigs from one source and write the result to a JSON file.

One call reads one page or one list of known URLs and returns gigs and follow-ups;
it does not crawl further, open a database or start a collector. The request file:

    {"method": "category", "url": "https://www.fiverr.com/categories/video-animation/ugc-videos?page=1"}

methods: sitemap, category, seller, search, related (each with "url") and
external (with "items": known gig URLs and an optional "source").

    python -X utf8 -B run.py --module fl_curiosity.runs.fiverr_discover --input request.json --output result.json
"""

from ..fiverr.internals.discover import main

if __name__ == "__main__":
    raise SystemExit(main())
