"""The newest jobs of all Upwork (/nx/search/jobs/?sort=recency&page=1), read every 30 s.

The same page as kinds/search.py, kept as a kind of its own so the queue takes it before
everything else and reads it again soon: new jobs are found here first. Its next pages and
finer searches are ordinary searches.
"""

from urllib.parse import parse_qs, urlsplit

from ...kind import Kind
from . import search

SOURCE = search.search_url({})


def matches(url):
    parts = urlsplit(url)
    query = {key: values[0] for key, values in parse_qs(parts.query).items()}
    return (
        search.matches(url)
        and parts.path.rstrip("/") == "/nx/search/jobs"
        and query
        in (
            {"sort": "recency", "page": "1"},
            {"sort": "recency"},
            {"sort": "recency", "per_page": search.PER_PAGE, "page": "1"},
            {"sort": "recency", "per_page": search.PER_PAGE},
        )
    )


# The rows of a head page are those of a search page (entity_map reads records()).
records = search.records

KIND = Kind(
    kind="head",
    task="listing",
    matches=matches,
    parse=search.parse,
    save=search.save,
    leads_to=search.leads_to,
    complete=search.complete,
)
