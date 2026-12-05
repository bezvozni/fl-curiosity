"""Every kind of Freelancehunt page, one module each.

A module holds everything about its page: URL check, request, parse, shot, the SQL that
saves it, what it leads to and when a capture is complete, ending with a KIND row. The
queue, the worker pool and the saver read ENTITIES, so a new kind is a new module here,
its tables in db/schema_v2.sql, its URL in urls.py and one line below.
"""

from ..urls import entity
from . import employer, freelancer, project, showcase

# The order is the order in which the queue gives free workers each kind in turn.
ENTITIES = (project.KIND, employer.KIND, freelancer.KIND, showcase.KIND)
BY_KIND = {item.kind: item for item in ENTITIES}


def children(kind, data):
    """Entity URLs that a saved page leads to, once each, in page order."""
    return list(dict.fromkeys(entity(url)[2] for url in BY_KIND[kind].leads_to(data)))


def capture_complete(kind, data):
    return BY_KIND[kind].complete(data)
