"""API v2 adapter, recovered from C:/captcha/freelancehunt/fh_api.py.

Keep the original API resources, including attributes not normalized here.
The new queue follows links.next instead of the old in-memory generator.
"""

import json
from urllib.parse import urlencode, urlsplit

from ..model import Page, ParseError, Record, Request

NAME = "freelancehunt"
DOMAINS = ("api.freelancehunt.com",)
BASE = "https://api.freelancehunt.com/v2"


def start_url(query=""):
    params = {"page[size]": 50}
    if query:
        # The API filters skill IDs, not a free-text search. Never silently
        # substitute a narrow skill for the user's requested whole feed.
        if not all(part.isdigit() for part in query.split(",")):
            raise ValueError("Freelancehunt query must contain comma-separated skill IDs")
        params["filter[skill_id]"] = query
    return BASE + "/projects?" + urlencode(params, safe="[],")


def parse(body, url, kind="listing"):
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError) as exc:
        raise ParseError("Freelancehunt response is not JSON") from exc
    if not isinstance(payload, dict) or "data" not in payload:
        raise ParseError("Freelancehunt response has no data resource")
    items = payload["data"] if kind == "listing" else [payload["data"]]
    if not isinstance(items, list):
        raise ParseError("Freelancehunt data must be a list")
    records = []
    for item in items:
        if not isinstance(item, dict) or item.get("type") != "project":
            raise ParseError("Unexpected Freelancehunt resource type")
        attrs = item.get("attributes")
        if not isinstance(attrs, dict) or not item.get("id") or not attrs.get("name"):
            raise ParseError("Project has no ID/title/attributes")
        if kind == "detail" and urlsplit(url).path.rstrip("/") != "/v2/projects/" + str(item["id"]):
            raise ParseError("Freelancehunt project identity mismatch")
        links = item.get("links", {}).get("self", {})
        records.append(
            Record(
                str(item["id"]),
                "project",
                attrs["name"],
                links.get("web") or BASE + "/projects/" + str(item["id"]),
                attrs.get("description") or "",
                attrs.get("published_at"),
                item,
            )
        )
    followups = []
    nxt = (payload.get("links") or {}).get("next")
    if nxt:
        parsed = urlsplit(nxt)
        if (
            parsed.scheme != "https"
            or parsed.hostname != DOMAINS[0]
            or parsed.path != "/v2/projects"
        ):
            raise ParseError("Unexpected Freelancehunt pagination URL")
        followups.append(Request(nxt))
    return Page(records, followups)
