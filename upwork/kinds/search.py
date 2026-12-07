"""Search and category pages: job cards in their order, paging and the next page.

/nx/search/jobs/?...&page=N is the fresh-jobs source (server Nuxt state plus visible cards);
/freelance-jobs/<category>/ is a public category sample. A search is its URL without the
page number; every fetch adds its card positions, so rankings stay comparable over time.
"""

from urllib.parse import parse_qs, urlencode, urlsplit

from ...model import ParseError
from ...snapshots import encode
from .. import parser
from ..db.core import snapshot
from ...kind import Kind

UPSERT_CARD = """
INSERT INTO jobs(job_id,url,title,description,published_at,contract_model,budget,hourly_min,
    hourly_max,card_json,first_seen_at,card_observed_at,last_seen_at)
VALUES(:job_id,:url,:title,:description,:published_at,:contract_model,:budget,:hourly_min,
    :hourly_max,:card_json,:observed_at,:observed_at,:observed_at)
ON CONFLICT(job_id) DO UPDATE SET
    title=coalesce(jobs.title, excluded.title),
    description=coalesce(jobs.description, excluded.description),
    published_at=coalesce(jobs.published_at, excluded.published_at),
    contract_model=coalesce(jobs.contract_model, excluded.contract_model),
    budget=coalesce(jobs.budget, excluded.budget),
    hourly_min=coalesce(jobs.hourly_min, excluded.hourly_min),
    hourly_max=coalesce(jobs.hourly_max, excluded.hourly_max),
    card_json=CASE WHEN coalesce(jobs.card_observed_at,'') > excluded.card_observed_at
        THEN jobs.card_json ELSE excluded.card_json END,
    card_observed_at=max(coalesce(jobs.card_observed_at,''), excluded.card_observed_at),
    first_seen_at=min(jobs.first_seen_at, excluded.first_seen_at),
    last_seen_at=max(jobs.last_seen_at, excluded.last_seen_at)
"""

INSERT_PAGE = """
INSERT OR REPLACE INTO search_pages(search_url,page,observed_at,total,per_page,card_count)
VALUES(?,?,?,?,?,?)
"""

INSERT_POSITION = """
INSERT OR REPLACE INTO search_positions(search_url,observed_at,position,job_id)
VALUES(?,?,?,?)
"""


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
    """A card's data without what only says where it stood: the position goes to
    search_positions, so a job that moved in the results does not make a new card snapshot."""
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
    return {
        "search_url": search_url,
        "page": number,
        "total": (meta.get("paging") or {}).get("total"),
        "per_page": meta.get("per_page"),
        "cards": cards,
        "next_url": following[0] if following else None,
    }


def save(db, data, observed_at):
    db.execute(
        INSERT_PAGE,
        (
            data["search_url"],
            data["page"],
            observed_at,
            data["total"],
            data["per_page"],
            len(data["cards"]),
        ),
    )
    offset = (data["page"] - 1) * (data["per_page"] or len(data["cards"]))
    added = 0
    for position, card in enumerate(data["cards"], start=offset + 1):
        db.execute(UPSERT_CARD, dict(card, card_json=encode(card), observed_at=observed_at))
        db.execute(INSERT_POSITION, (data["search_url"], observed_at, position, card["job_id"]))
        added += snapshot(db, "job_card", card["job_id"], card, observed_at)
    return {"search_pages": 1, "jobs": len(data["cards"]), "job_card_snapshots": added}


def leads_to(data):
    urls = [card["url"] for card in data["cards"]]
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
