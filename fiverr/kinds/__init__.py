"""Every Fiverr entity, one module each (entity-map/fiverr.md lists their tables).

A module holds what is specific to its page: URL match, parse (on the shared decoder in
parsing/page.py), ``records(data)`` - the entities and links the page saw (no SQL; the
shared layout is results.py), what it leads to and when a page is complete, ending with a
KIND row, plus the discovery call for the same page. A new page is a new module here, its URL
rule in urls.py and one line below; a new entity is a table in db/schema.sql.
"""

from . import category, directory, gig, listing, portfolio, reviews, seller, sitemap

# The order is the order in which a URL is matched: the first kind that matches wins.
ENTITIES = (
    directory.KIND,
    sitemap.KIND,
    portfolio.KIND,
    reviews.KIND,
    category.KIND,
    listing.KIND,
    gig.KIND,
    seller.KIND,
)
BY_KIND = {item.kind: item for item in ENTITIES}


def kind_of(url, task=None):
    """The entity whose page a URL is; task (listing or detail) narrows it for queue pages."""
    for item in ENTITIES:
        if (task is None or item.task == task) and item.matches(url):
            return item
    return None
