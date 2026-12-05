"""Every kind of Upwork page, one module each.

A module holds what is specific to its page: URL match, parse (on parser.parse), the SQL that
saves it to the v2 database, what it leads to and when a page is complete, ending with a KIND
row. A new kind is a new module here, its tables in db/schema_v2.sql and one line below.
"""

from . import job, search

# The order is the order in which a URL is matched: the first kind that matches wins.
ENTITIES = (job.KIND, search.KIND)
BY_KIND = {item.kind: item for item in ENTITIES}


def kind_of(url, task=None):
    """The kind of a page URL; task (listing or detail) narrows it for queue pages."""
    for item in ENTITIES:
        if (task is None or item.task == task) and item.matches(url):
            return item
    return None
