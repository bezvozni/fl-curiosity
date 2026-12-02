"""Lossless API resource collection using the shared durable queue."""

import json
from urllib.parse import urlsplit

from ..model import Page, ParseError, Record, Request
from ..transport import validate_url

NAME = "freelancehunt-api"
DOMAINS = ("api.freelancehunt.com",)
BASE = "https://api.freelancehunt.com/v2"


def start_url(query=""):
    return BASE + "/projects"


def parse(body, url, kind="listing"):
    validate_url(url, DOMAINS)
    if not urlsplit(url).path.startswith("/v2/"):
        raise ParseError("invalid_api_resource_path")
    payload = json.loads(body.decode("utf-8-sig"))
    if not isinstance(payload, dict) or "errors" in payload or "data" not in payload:
        raise ParseError("api_resource_envelope_invalid")
    items = payload["data"]
    single = isinstance(items, dict)
    items = [items] if single else items
    if not isinstance(items, list):
        raise ParseError("api_resource_data_invalid")
    records = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("type"), str) or not item["type"]:
            raise ParseError("api_resource_type_invalid")
        ident = item.get("id")
        if type(ident) not in (int, str) or not str(ident).isdigit() or int(ident) < 1:
            raise ParseError("api_resource_id_invalid")
        requested = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1]
        if single and requested.isdigit() and str(ident) != requested:
            raise ParseError("api_resource_identity_mismatch")
        attrs = item.get("attributes", {})
        if not isinstance(attrs, dict):
            raise ParseError("api_resource_attributes_invalid")
        title = (
            attrs.get("name")
            or attrs.get("login")
            or attrs.get("title")
            or item["type"] + " " + str(ident)
        )
        records.append(
            Record(
                str(ident),
                item["type"],
                str(title),
                url,
                description=str(attrs.get("description") or ""),
                data=item,
            )
        )
    next_url = (payload.get("links") or {}).get("next")
    followups = []
    if next_url:
        validate_url(next_url, DOMAINS)
        if urlsplit(next_url).path != urlsplit(url).path:
            raise ParseError("api_resource_pagination_identity_mismatch")
        followups.append(Request(next_url))
    return Page(records, followups)
