"""Every kind of Upwork page, one module each.

A module holds what is specific to its page: URL match, its parse (pure, no network),
``records(data)`` - the entities the page saw (no SQL; the shared layout is results.py), what
it leads to and when a page is complete, ending with a KIND row. A new page is a new module
here and one line below; a new entity kind is one line in db/core.py KINDS.
"""

from . import category, directory, head, job, search

# The order is the order in which a URL is matched: the first kind that matches wins.
ENTITIES = (head.KIND, job.KIND, search.KIND, category.KIND, directory.KIND)
BY_KIND = {item.kind: item for item in ENTITIES}


def kind_of(url, task=None):
    """The kind of a page URL; task (listing or detail) narrows it for queue pages."""
    for item in ENTITIES:
        if (task is None or item.task == task) and item.matches(url):
            return item
    return None
