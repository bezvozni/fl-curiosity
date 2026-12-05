"""Every kind of page the Freelancehunt collector takes, in one table.

The queue, the worker pool and the saver read this table, so a new kind of page needs no
change in internals/. Adding one (the recipe is in docs/adr/0005-platform-code-layout.md):
its URL in urls.py, fetch/<kind>.py, parsing/<kind>.py, shot_<kind> in shot.py, save_<kind>
in db/save.py with its tables in db/schema_v2.sql, what it leads to in plan.py, and a row here.
"""

from dataclasses import dataclass
from typing import Callable

from .db.save import save_employer, save_freelancer, save_project, save_showcase
from .shot import shot_employer, shot_freelancer, shot_project, shot_showcase


@dataclass(frozen=True)
class Entity:
    kind: str  # its name in the queue, in urls.entity() and in the database
    path: str  # the start of its URL after https://freelancehunt.com/
    shot: Callable  # shot(url, fetch=..., on_raw=...) -> parsed data
    save: Callable  # save(data, database, acquisition_id) -> receipt
    refresh: str  # which interval re-shoots it: "project", "profile" or "portfolio"
    url_field: str = "url"  # the field of the parsed data that holds the page's own URL
    media: bool = False  # the pool downloads its media files after the shot


def save_one_project(data, database, acquisition_id):
    return save_project([data], database, acquisition_id=acquisition_id)


def save_one_employer(data, database, acquisition_id):
    return save_employer(data, database, acquisition_id=acquisition_id)


def save_one_freelancer(data, database, acquisition_id):
    return save_freelancer(data, database, acquisition_id=acquisition_id)


def save_one_showcase(data, database, acquisition_id):
    return save_showcase(data, database=database, acquisition_id=acquisition_id)


# The order is the order in which the queue gives free workers each kind in turn.
ENTITIES = (
    Entity("project", "project", shot_project, save_one_project, "project"),
    Entity("employer", "employer", shot_employer, save_one_employer, "profile"),
    Entity("freelancer", "freelancer", shot_freelancer, save_one_freelancer, "profile"),
    Entity(
        "showcase",
        "showcase/work",
        shot_showcase,
        save_one_showcase,
        "portfolio",
        url_field="source_url",
        media=True,
    ),
)
BY_KIND = {entity.kind: entity for entity in ENTITIES}
