from dataclasses import dataclass, field
from urllib.parse import urlsplit


class ParseError(ValueError):
    """A response did not satisfy a platform's data contract."""


class BlockedError(ParseError):
    """A challenge, CAPTCHA or authentication wall requires intervention."""


@dataclass
class Record:
    id: str
    kind: str
    title: str
    url: str
    description: str = ""
    published_at: str | None = None
    data: dict = field(default_factory=dict)


@dataclass
class Request:
    url: str
    kind: str = "listing"


@dataclass
class Page:
    records: list[Record]
    followups: list[Request]
    complete: bool = True


def validate_url(url, domains):
    """An https URL on one of the platform's hosts, with no credentials or odd port."""
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.hostname not in domains
        or parts.username
        or parts.password
        or parts.port not in (None, 443)
    ):
        raise ParseError("Request URL is outside the platform HTTPS allowlist")
    return url
