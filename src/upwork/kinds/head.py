"""The newest jobs of all Upwork (/nx/search/jobs/?sort=recency), every page of that search.

The same page as kinds/search.py, kept as a kind of its own so the queue takes it before
everything else: new jobs are found here first, 50 on a page, also when the gateway lets few
pages through. Page 1 is read again after a pause that follows the rate of new jobs
(upwork/collect.py: head_pause), the next pages when a walk comes to them. Finer searches are
ordinary searches.
"""

from urllib.parse import parse_qs, urlsplit

from collector.kind import Kind
from . import search

SOURCE = search.search_url({})


def matches(url):
    parts = urlsplit(url)
    query = {key: values[0] for key, values in parse_qs(parts.query).items()}
    if query.get("per_page") == search.PER_PAGE and query.get("page", "1").isdigit():
        query.pop("page", None)
    return (
        search.matches(url)
        and parts.path.rstrip("/") == "/nx/search/jobs"
        and query
        in (
            {"sort": "recency", "page": "1"},
            {"sort": "recency"},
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
