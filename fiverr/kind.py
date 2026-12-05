"""What every kind of Fiverr page provides; one module in kinds/ fills one Kind."""

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Kind:
    kind: str  # its name in the v7 database and in replay reports
    task: str  # the queue task kind its pages carry in the catalogue: listing or detail
    matches: Callable  # matches(url) -> True when the URL is a page of this kind
    parse: Callable  # parse(body, url) -> dict; pure, so archived raw pages re-parse offline
    save: Callable  # save(db, data, observed_at) -> {table or count: number}
    leads_to: Callable  # leads_to(data) -> URLs of other pages to queue
    complete: Callable  # complete(data) -> True when nothing on the page is missing
