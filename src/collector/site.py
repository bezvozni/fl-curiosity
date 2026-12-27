"""What differs between platforms: a ``Site`` and the ``Follow`` of a saved page."""

from dataclasses import dataclass, field
from typing import Any, Callable

HOUR = 3600

DAY = 86400

NEVER = 100 * 365 * DAY  # a page read once is never fetched again

MEDIA = "media"


def no_media(kind, data):
    return []


@dataclass(frozen=True)
class Follow:
    """Pages a saved page leads to: add queues new URLs only; wake also makes known ones ready;
    rest maps URL prefixes not wanted now to the seconds every queued URL that starts with one
    waits (nothing new is queued); revive queues new URLs and starts given-up and gone ones
    again (a page still named by the site must not stay lost); due maps URL prefixes to the
    seconds by which every queued URL that starts with one is ready (a page wanted again after a
    rest)."""

    add: list = field(default_factory=list)
    wake: list = field(default_factory=list)
    revive: list = field(default_factory=list)
    rest: dict = field(default_factory=dict)
    due: dict = field(default_factory=dict)


def follow_leads(kind, data, created):
    """The default: every URL the kind leads to, queued once."""
    return Follow(add=list(kind.leads_to(data)))


@dataclass(frozen=True)
class Site:
    name: str  # parser.platform of the telemetry (service parser-<name>) and log name
    prepare: Callable  # prepare(database)
    kinds: Any  # the platform's kinds module: BY_KIND, kind_of
    seeds: tuple  # URLs queued at every start (once)
    order: tuple  # page kinds in the order ready pages are taken
    refresh: Callable  # refresh(kind_name, data) -> seconds until the page is fetched again
    page: Callable  # the site adapter: page(url) -> gateway.Response
    queue_url: Callable | None = None  # queue_url(url) -> (url, kind name) or (None, None)
    follow: Callable = follow_leads  # follow(kind, data, created) -> Follow
    # walk(kind_name, data, created) -> storage.walk.Page of a newest-first listing, or None:
    # its next pages are read down to the time the listing was covered to (ADR-0019).
    walk: Callable | None = None
    media_wanted: Callable = no_media  # media_wanted(kind_name, data) -> file URLs
    media: Callable | None = None  # media(url) -> (bytes, content type)
    # places(db) -> Place rows for the URLs in the TEMP table placing(url): where each
    # downloaded file goes in cloud storage (collector.offload); None: all go to _unlinked/.
    places: Callable | None = None
    # instead(kind_name, url) -> URLs queued, in the same transaction, when a page is given up
    # (not gone), so what the page would have led to is not lost with it.
    instead: Callable | None = None
    # The platform's data checks: a module with RULES and CHECKS (<platform>/db/rules.py).
    integrity: object | None = None

    def seed_urls(self):
        """The queue URLs of the seeds: the pages collection starts from, never given up."""
        return {url for url, _ in map(self.key, self.seeds) if url is not None}

    def key(self, url):
        if self.queue_url is not None:
            return self.queue_url(url)
        kind = self.kinds.kind_of(url)
        return (url, kind.kind) if kind is not None else (None, None)
