"""What every kind of page must provide; one module in kinds/ fills one Kind."""

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Kind:
    kind: str  # its name in the queue, in urls.entity() and in the database
    path: str  # the start of its URL after https://freelancehunt.com/
    refresh: str  # which interval re-shoots it: "project", "profile" or "portfolio"
    shot: Callable  # shot(url, fetch=..., on_raw=...) -> parsed data
    parse: Callable  # parse(raw) -> data; pure, so saved raw pages re-parse offline
    save: Callable  # save(data, database, acquisition_id) -> receipt
    leads_to: Callable  # leads_to(data) -> URLs of other pages to queue
    complete: Callable  # complete(data) -> True when nothing in the capture is missing
    url_field: str = "url"  # the field of the parsed data that holds the page's own URL
    media: bool = False  # the pool downloads its media files after the shot
