"""The /categories directory: every category listing URL; nothing of its own to save."""

from urllib.parse import urlsplit

from ...kind import Kind
from ..parsing.page import parse as parse_page


def matches(url):
    return urlsplit(url).path.rstrip("/") == "/categories"


def parse(body, url):
    page = parse_page(body, url, "listing")
    return {"url": url, "listings": [item.url for item in page.followups]}


def save(db, data, observed_at):
    return {"listings": len(data["listings"])}


def leads_to(data):
    return list(data["listings"])


def complete(data):
    return bool(data["listings"])


KIND = Kind("directory", "listing", matches, parse, save, leads_to, complete)
