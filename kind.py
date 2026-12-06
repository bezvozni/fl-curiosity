"""The contract of one entity: what every module in <platform>/kinds/ provides.

One entity (a kind of page: job, gig, seller, reviews...) is one file
<platform>/kinds/<kind>.py that ends with ``KIND = Kind(...)``, and one line in the
platform's registry ``ENTITIES`` (kinds/__init__.py). The machinery (queue, workers,
replay, entity maps) learns entities only from there. tests/core/test_entity_contract.py
checks every registered entity against this contract and against its saved samples in
tests/fixtures/<platform>/samples/ (see samples.py).

Freelancehunt, the first platform, keeps its own richer row (freelancehunt/kind.py:
path, shot, refresh); Fiverr, Upwork and every new platform use this one.
"""

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Kind:
    kind: str  # its name: file kinds/<kind>.py, database, replay reports, entity map
    task: str  # the queue task kind its pages carry: listing or detail
    matches: Callable  # matches(url) -> True when the URL is a page of this kind
    parse: Callable  # parse(body, url) -> dict; pure, so a saved page re-parses offline
    save: Callable  # save(db, data, observed_at) -> {table or count: number}
    leads_to: Callable  # leads_to(data) -> URLs of other pages to queue
    complete: Callable  # complete(data) -> True when nothing on the page is missing
