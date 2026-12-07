from dataclasses import dataclass, field


class ParseError(ValueError):
    """A response did not satisfy a platform's data contract."""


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
