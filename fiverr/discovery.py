"""Discovery: find gigs from one page or list without a database.

The result types every discovery call returns, the checks they share and the import of known
URLs; no network here. The page-specific parts are in
kinds/ (listing, gig -> related, seller, sitemap); FiverrDiscovery and its one
Request Gateway GET are in sdk.py.
"""

from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

from ..model import ParseError
from .parsing.page import _decode
from .urls import gig_url, public_url

# Final answers about a page: the queue does not retry them (fiverr/collect.py GONE_ERRORS).
GIG_UNAVAILABLE = "fiverr_gig_unavailable"
SELLER_IS_AGENCY = "fiverr_seller_is_agency"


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
    if canonical and urlsplit(public_url(canonical)).path.startswith("/agencies/"):
        # A seller who joined an agency: the profile now opens the agency page.
        raise ParseError(SELLER_IS_AGENCY)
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


# Known URLs from the caller (a search engine, a list, an old run); no network.


def parse_external(items, *, source="provided-results"):
    """items: gig URLs, or dicts with url and optional id and title."""
    if not isinstance(items, (list, tuple)) or not isinstance(source, str) or not source.strip():
        raise ParseError("discovery_invalid_external_input")
    gigs = []
    for index, row in enumerate(items):
        if isinstance(row, str):
            row = {"url": row}
        if not isinstance(row, dict):
            raise ParseError("discovery_invalid_external_item")
        target = gig_url(row.get("url"))
        identity = native_id(row["id"]) if row.get("id") is not None else None
        title = row.get("title")
        if title is not None and not isinstance(title, str):
            raise ParseError("discovery_invalid_external_title")
        gigs.append(Gig(target, identity, title, f"items[{index}]"))
    return DiscoveryResult(
        "external",
        source,
        unique_gigs(gigs),
        pagination="not_applicable",
        limitations=(
            "Supplied results only; engine querying, freshness and coverage belong to the caller.",
        ),
    )
