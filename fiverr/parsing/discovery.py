"""What every discovery call returns: gigs found, follow-ups to fetch next, and the source's limits.

Also the two checks every discovery parser shares: decoding Fiverr's server JSON and
validating a native gig id. No network, files or database.
"""

from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

from ...model import ParseError
from ..urls import public_url
from .page import _decode


@dataclass(frozen=True)
class Gig:
    url: str | None  # None when the source names only the native id
    id: str | None = None  # native gig id as a string; never inferred from the URL
    title: str | None = None
    evidence: str = ""  # where in the source document the gig was found


@dataclass(frozen=True)
class Followup:
    method: str  # the discovery call that reads this URL: sitemap, category, search, seller
    url: str


@dataclass(frozen=True)
class DiscoveryResult:
    source: str
    source_url: str
    gigs: tuple[Gig, ...] = ()
    followups: tuple[Followup, ...] = ()
    pagination: str = "unknown"  # more, end, unknown or not_applicable
    limitations: tuple[str, ...] = ()

    def to_dict(self):
        """No inferred IDs, database objects, credentials or whole-site success flag."""
        value = asdict(self)
        value["gigs"] = [asdict(gig) for gig in self.gigs]
        value["followups"] = [asdict(item) for item in self.followups]
        value["limitations"] = list(self.limitations)
        return value


def unique_gigs(items):
    """Remove exact (url, id) duplicates within one result, keeping the first evidence."""
    result, seen = [], set()
    for item in items:
        identity = (item.url, item.id)
        if identity not in seen:
            seen.add(identity)
            result.append(item)
    return tuple(result)


def decode(body, url):
    """Server JSON from an HTML page, JSON bytes or an already decoded dict.

    Uses the canonical page decoder, so challenge pages raise as they do for collectors.
    """
    if isinstance(body, dict):
        return body
    data, _, canonical = _decode(body)
    if canonical and urlsplit(public_url(canonical)).path != urlsplit(public_url(url)).path:
        raise ParseError("discovery_document_identity_mismatch")
    return data


def native_id(value):
    """A positive decimal gig id as a string."""
    if type(value) not in (int, str) or not str(value).isascii() or not str(value).isdigit():
        raise ParseError("discovery_invalid_gig_id")
    if int(value) <= 0:
        raise ParseError("discovery_invalid_gig_id")
    return str(value)
