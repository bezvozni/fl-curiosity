"""Search and category pages: job cards, the next page and finer searches.

/nx/search/jobs/?...&page=N (newest first) is the fresh-jobs source (server Nuxt state plus
visible cards); /freelance-jobs/<category>/ is a public category sample. A card is kept only
the first time its job is seen (Ars, 2026-12-07: a job already in the database is skipped);
its job page is the job's data. A search whose paging stops short of the site's total is
split by the site's own categories and filters (splits), so every job stays reachable.
"""

from urllib.parse import parse_qs, urlencode, urlsplit

from ...model import ParseError
from .. import parser
from ..db.core import saving
from ...kind import Kind
from ...results import Seen

# Searches by client hires: the search page lists no hires facet, but the site accepts these
# ranges (the Video & Animation routes in collection-scope.json use them).
CLIENT_HIRES = ("0", "1-9", "10-")
# Upwork pages a search up to this many pages; a larger total is split at once.
PAGE_LIMIT = 500


def search_url(params):
    """A newest-first search with these parameters, first page."""
    return parser.BASE + "/nx/search/jobs/?" + urlencode(dict(params, sort="recency", page="1"))


def partition_sources(url, metadata):
    """Split a capped search using the site's own taxonomy and filter values."""
    params = {
        key: values[0] for key, values in parse_qs(urlsplit(url).query).items() if key != "page"
    }
    groups = metadata.get("categories", [])
    if not params.get("category2_uid") and not params.get("subcategory2_uid"):
        return [search_url({**params, "category2_uid": group["value"]}) for group in groups]
    if not params.get("subcategory2_uid"):
        group = next((g for g in groups if g["value"] == params["category2_uid"]), None)
        params.pop("category2_uid")
        return (
            [
                search_url({**params, "subcategory2_uid": child["value"]})
                for child in group["children"]
            ]
            if group
            else []
        )
    for name in ("t", "contractor_tier"):
        options = metadata.get("split_options", {}).get(name, [])
        if name not in params and options:
            return [search_url({**params, name: value}) for value in options]
    if "client_hires" not in params:
        return [search_url({**params, "client_hires": value}) for value in CLIENT_HIRES]
    return []


def capped_listing(metadata):
    """The site stopped paging before its own total: the rest is only reachable by a split."""
    paging = metadata.get("paging", {})
    total = paging.get("total")
    return total is not None and total > paging.get("offset", 0) + paging.get("count", 0)


def _path(url):
    return urlsplit(url).path.rstrip("/")


def matches(url):
    parts = urlsplit(url)
    if parts.hostname not in parser.DOMAINS:
        return False
    path = _path(url)
    return path == "/nx/search/jobs" or (
        path.startswith("/freelance-jobs/")
        and path.count("/") == 2
        and path != "/freelance-jobs/apply"
    )


def search_key(url):
    """The search URL without its page number, query keys sorted; and the page number."""
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    page = int(query.pop("page", ["1"])[0])
    if page < 1:
        raise ParseError("upwork_search_page_invalid")
    flat = sorted((key, values[0]) for key, values in query.items())
    address = parser.BASE + parts.path.rstrip("/") + "/"
    return (address + "?" + urlencode(flat) if flat else address), page


def card_data(data):
    """A card's data without what only says where it stood in the results."""
    data = {k: v for k, v in data.items() if k != "search_page"}
    server = data.get("server_source")
    if isinstance(server, dict) and "relevanceEncoded" in server:
        data["server_source"] = {k: v for k, v in server.items() if k != "relevanceEncoded"}
    return data


def parse(body, url):
    page = parser.parse(body, url, "listing")
    search_url, number = search_key(url)
    meta = page.records[0].data.get("search_page", {}) if page.records else {}
    cards = []
    for record in page.records:
        terms = record.data.get("current_terms") or {}
        cards.append(
            {
                "job_id": record.id,
                "url": record.url,
                "title": record.title,
                "description": record.description,
                "published_at": record.published_at,
                "contract_model": terms.get("model"),
                "budget": terms.get("budget"),
                "hourly_min": terms.get("hourly_min"),
                "hourly_max": terms.get("hourly_max"),
                "data": card_data(record.data),
            }
        )
    following = [r.url for r in page.followups if r.kind == "listing"]
    total = (meta.get("paging") or {}).get("total")
    per_page = meta.get("per_page")
    splits = []
    if meta and (
        (not following and capped_listing(meta))
        or (number == 1 and total and per_page and total > per_page * PAGE_LIMIT)
    ):
        splits = partition_sources(url, meta)
    return {
        "search_url": search_url,
        "page": number,
        "total": (meta.get("paging") or {}).get("total"),
        "per_page": meta.get("per_page"),
        "cards": cards,
        "next_url": following[0] if following else None,
        "splits": splits,
    }


def records(data):
    items = []
    for card in data["cards"]:
        items.append(Seen("job", card["job_id"]))
        items.append(Seen("job_card", card["job_id"], card, once=True))
    return items


save = saving(records)


def leads_to(data):
    """Every page this one names; the collector follows only new jobs (upwork/collect.py)."""
    urls = [card["url"] for card in data["cards"]] + data["splits"]
    return urls + ([data["next_url"]] if data["next_url"] else [])


def complete(data):
    """A page is complete when the server paging confirms its card count."""
    if data["total"] is None or not data["per_page"]:
        return False
    expected = min(data["per_page"], max(0, data["total"] - (data["page"] - 1) * data["per_page"]))
    return len(data["cards"]) == expected


KIND = Kind(
    kind="search",
    task="listing",
    matches=matches,
    parse=parse,
    save=save,
    leads_to=leads_to,
    complete=complete,
)
