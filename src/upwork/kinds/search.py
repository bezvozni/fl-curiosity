"""Search pages: job cards, the next page and finer searches.

/nx/search/jobs/?...&page=N (newest first) is the fresh-jobs source (server Nuxt state plus
visible cards). A card is kept only
the first time its job is seen (a job already in the database is skipped);
its job page is the job's data. The card's description and skills are kept too (job_brief): the
page of a private listing shows a visitor nothing. A search whose paging stops short of the site's total is
split by the site's own categories and filters (splits), so every job stays reachable.
"""

import re
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from collector.kind import Kind
from collector.model import ParseError, Record
from collector.storage import Ref, Seen, saving, unmapped
from ..fields import FIELD_VERSION, contract_terms, parse_dom_card
from ..nuxt import state, timestamp
from ..urls import BASE, DOMAINS, job_link
from .job import TYPES, known, price

# Searches by client hires: the search page lists no hires facet, but the site accepts these
# ranges (the Video & Animation routes in collection-scope.json use them).
CLIENT_HIRES = ("0", "1-9", "10-")
# Upwork pages a search up to this many jobs; a larger total is split at once.
RESULT_LIMIT = 5000
# Jobs per search page: the site's default is 10, it honours per_page=50 (probe through the
# gateway, 07.12.2026, issue #148), which takes 5 times fewer search pages.
PER_PAGE = "50"


def search_url(params):
    """A newest-first search with these parameters, first page."""
    query = dict(params, sort="recency", per_page=PER_PAGE, page="1")
    return BASE + "/nx/search/jobs/?" + urlencode(query)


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
    if parts.hostname not in DOMAINS:
        return False
    return _path(url) == "/nx/search/jobs"


def search_key(url):
    """The search URL without its page number, query keys sorted; and the page number."""
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    page = int(query.pop("page", ["1"])[0])
    if page < 1:
        raise ParseError("upwork_search_page_invalid")
    flat = sorted((key, values[0]) for key, values in query.items())
    address = BASE + parts.path.rstrip("/") + "/"
    return (address + "?" + urlencode(flat) if flat else address), page


def card_data(data):
    """A card's data without what only says where it stood in the results."""
    data = {k: v for k, v in data.items() if k != "search_page"}
    server = data.get("server_source")
    if isinstance(server, dict) and "relevanceEncoded" in server:
        data["server_source"] = {k: v for k, v in server.items() if k != "relevanceEncoded"}
    return data


def card(card):
    """One job card (title, url, visible text) as a job Record of scope listing_card."""
    identity, url = job_link(card.get("url", ""))
    title = card.get("title")
    if not isinstance(title, str) or not title.strip():
        raise ParseError("upwork_card_title_missing")
    text = card.get("raw_text", "")
    header, _, description = text.partition("\n\n")
    fields = parse_dom_card(
        dict(card, url=url, raw_text=card.get("contract_text", header)),
        parser_version=FIELD_VERSION,
        strict_id=False,
    )
    return Record(
        id=identity,
        kind="job",
        title=title.strip(),
        url=url,
        description=card.get("description") or description,
        data={
            "source_format": "listing_card",
            "source": card,
            "current_terms": contract_terms(card.get("contract_text", header)),
            "scope": "listing_card",
            "detail_complete": False,
            "normalized": fields,
        },
    )


def next_page(soup, url):
    """The next search page named by the page, checked to be the same search, or None."""
    current = int(parse_qs(urlsplit(url).query).get("page", ["1"])[0])
    for control in soup.select(
        'button[data-test="pagination-next"], button[aria-label="Next page"]'
    ):
        if control.get("aria-disabled") != "true" and not control.has_attr("disabled"):
            raise ParseError("upwork_active_pagination_requires_browser")
    candidates = soup.select(
        'a[rel="next"], a[data-test="pagination-next"], '
        '[data-test="pagination-next"] a[href], a[aria-label="Next page"], '
        'a[data-test="next-page"][href]'
    )
    for element in candidates:
        if element.get("aria-disabled") == "true" or element.has_attr("disabled"):
            continue
        target = urljoin(url, element.get("href", ""))
        parts = urlsplit(target)
        if (
            parts.scheme != "https"
            or parts.hostname not in DOMAINS
            or parts.username
            or parts.password
            or parts.port not in (None, 443)
            or not parts.path.startswith("/nx/search/jobs")
        ):
            raise ParseError("upwork_pagination_target_invalid")
        query = parse_qs(parts.query)
        if int(query.get("page", ["0"])[0]) != current + 1:
            raise ParseError("upwork_pagination_not_next")
        before = {k: v for k, v in parse_qs(urlsplit(url).query).items() if k != "page"}
        after = {k: v for k, v in query.items() if k != "page"}
        if before != after:
            raise ParseError("upwork_pagination_query_changed")
        return target
    return None


class PastEnd(Exception):
    """A search page beyond the site's own total: no jobs, and the honest end of the results.

    Upwork answers such a page with jobs [] while paging.count still echoes the page size; the
    total shrinks while a crawl goes on, so a queued page can land there.
    """


def server_search(soup, url, visible):
    """The jobs of the search's server state (vuex.jobsSearch) in order, with the visible cards.

    The first record carries search_page: paging, page size and the site's own categories and
    filter values, which splits use.
    """
    root = state(soup)
    if root is None:
        return visible
    payload = root.get("vuex", {}).get("jobsSearch")
    if payload is None:
        return visible
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ParseError("upwork_server_search_invalid")
    query = parse_qs(urlsplit(url).query)
    echoed = payload.get("searchQueryCache")
    if not isinstance(echoed, dict):
        raise ParseError("upwork_server_search_identity_mismatch")
    for name, values in query.items():
        if len(values) != 1 or str(echoed.get(name, "")) != values[0]:
            raise ParseError("upwork_server_search_identity_mismatch")
    if any(
        name not in query and str(value) not in ("", "1" if name == "page" else "")
        for name, value in echoed.items()
    ):
        raise ParseError("upwork_server_search_identity_mismatch")
    paging = payload.get("paging")
    if not isinstance(paging, dict) or any(
        type(paging.get(k)) is not int or paging[k] < 0 for k in ("total", "offset", "count")
    ):
        raise ParseError("upwork_server_search_paging_invalid")
    per_page = root.get("vuex", {}).get("jobsSearch", {}).get("jobsPerPage")
    page_number = int(query.get("page", ["1"])[0])
    if (
        type(per_page) is not int
        or per_page < 1
        or paging["offset"] != (page_number - 1) * per_page
    ):
        raise ParseError("upwork_server_search_paging_invalid")
    if not payload["jobs"] and not visible and paging["offset"] >= paging["total"]:
        raise PastEnd()
    records = {r.id: r for r in visible}
    ordered = []
    seen = set()
    for native in payload["jobs"]:
        if not isinstance(native, dict) or not re.fullmatch(r"~\d+", native.get("ciphertext", "")):
            raise ParseError("upwork_server_search_job_invalid")
        identity, address = job_link("/jobs/" + native["ciphertext"])
        if (
            identity in seen
            or not isinstance(native.get("title"), str)
            or not isinstance(native.get("description"), str)
        ):
            raise ParseError("upwork_server_search_job_invalid")
        seen.add(identity)
        record = records.get(identity) or Record(
            identity, "job", native["title"], address, native["description"]
        )
        record.data.update(
            server_source=native, source_format="nuxt_search+html", detail_complete=False
        )
        record.published_at = timestamp(native.get("publishedOn"))
        ordered.append(record)
    if set(records) - seen:
        raise ParseError("upwork_server_search_visible_mismatch")
    # paging.count echoes the page size; the last page holds only what is left of the total.
    if len(ordered) != min(paging["count"], max(paging["total"] - paging["offset"], 0)):
        raise ParseError("upwork_server_search_paging_invalid")
    filters = root.get("vuex", {}).get("jobsFilters", {}).get("filters", {})
    taxonomy = filters.get("categories")
    categories = []
    if taxonomy is not None:
        if not isinstance(taxonomy, list):
            raise ParseError("upwork_server_taxonomy_invalid")
        for group in taxonomy:
            if (
                not isinstance(group, dict)
                or group.get("urlName") != "category2_uid"
                or not re.fullmatch(r"\d{1,30}", str(group.get("value", "")))
            ):
                raise ParseError("upwork_server_taxonomy_invalid")
            children = []
            for child in group.get("subcategories", []):
                if child.get("urlName") != "subcategory2_uid" or not re.fullmatch(
                    r"\d{1,30}", str(child.get("value", ""))
                ):
                    raise ParseError("upwork_server_taxonomy_invalid")
                children.append(dict(value=str(child["value"]), label=child.get("label")))
            categories.append(
                dict(value=str(group["value"]), label=group.get("label"), children=children)
            )
    if ordered:
        options = {}
        for name, field in (("jobType", "t"), ("contractorTier", "contractor_tier")):
            facet = filters.get(name, {})
            if facet.get("name") == field:
                values = [str(option["value"]) for option in facet.get("options", [])]
                if not all(re.fullmatch(r"\d{1,2}", value) for value in values):
                    raise ParseError("upwork_server_taxonomy_invalid")
                options[field] = values
        ordered[0].data["search_page"] = dict(
            paging=paging, per_page=per_page, categories=categories, split_options=options
        )
    return ordered


def html_cards(soup, url):
    """The job cards visible in the HTML, first appearance of each job, in page order."""
    cards, seen = [], set()
    for element in soup.select('article, [data-test="job-tile"], [data-qa="job-tile"], .job-tile'):
        anchor = next(
            (
                a
                for a in element.select("a[href]")
                if re.search(r"/(?:jobs|freelance-jobs/apply)/.*~\d+", a["href"])
            ),
            None,
        )
        if anchor is None:
            continue
        identity, address = job_link(anchor["href"])
        if identity in seen:
            continue
        seen.add(identity)
        description = element.select_one(
            '[data-test="job-description-text"], [data-test="job-description"], '
            '[data-qa="job-description"], .job-description'
        )
        raw_text = element.get_text("\n", strip=True)
        contract_text = (
            raw_text.split(description.get_text("\n", strip=True), 1)[0]
            if description and description.get_text(strip=True)
            else raw_text
        )
        cards.append(
            card(
                {
                    "title": anchor.get_text(" ", strip=True),
                    "url": address,
                    "description": description.get_text(" ", strip=True) if description else None,
                    "raw_text": raw_text,
                    "contract_text": contract_text,
                    "native_url": urljoin(url, anchor["href"]),
                }
            )
        )
    return cards


def check_empty(soup):
    """A page without jobs must say so with the site's own empty marker."""
    empty = soup.select_one('[data-test="no-results"], [data-test="no-jobs"]')
    if empty is None:
        raise ParseError("upwork_listing_contract_missing")


def read(soup, url):
    """(jobs, next page URL or None) of a search page."""
    try:
        jobs = server_search(soup, url, html_cards(soup, url))
    except PastEnd:
        return [], None
    if not jobs:
        check_empty(soup)
    return jobs, next_page(soup, url)


def card_entry(record):
    """What a search card keeps of a job Record."""
    terms = record.data.get("current_terms") or {}
    return {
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


def parse(body, url):
    jobs, next_url = read(BeautifulSoup(body.decode("utf-8-sig"), "html.parser"), url)
    search_url, number = search_key(url)
    meta = jobs[0].data.get("search_page", {}) if jobs else {}
    cards = [card_entry(record) for record in jobs]
    total = (meta.get("paging") or {}).get("total")
    splits = []
    if meta and (
        (not next_url and capped_listing(meta)) or (number == 1 and total and total > RESULT_LIMIT)
    ):
        splits = partition_sources(url, meta)
    return {
        "search_url": search_url,
        "page": number,
        "total": (meta.get("paging") or {}).get("total"),
        "per_page": meta.get("per_page"),
        "cards": cards,
        "next_url": next_url,
        "splits": splits,
    }


def tier(text):
    """'jsn_Intermediate_206' -> 'intermediate'."""
    for name in ("entry", "intermediate", "expert"):
        if isinstance(text, str) and name in text.lower():
            return name
    return None


def card_row(card, search_url, page, position):
    """job_card columns of one card: what the search showed when the job was first seen."""
    native = card["data"].get("server_source") or {}
    client = native.get("client") or {}
    hourly = native.get("hourlyBudget") or {}
    contract = TYPES.get(native.get("type")) or card["contract_model"]
    return {
        "search_url": search_url,
        "page": page,
        "position": position,
        "title": card["title"],
        "published_at": card["published_at"],
        "contract_type": contract,
        "budget_cents": (
            known(price(native.get("amount")), price(card["budget"]))
            if contract == "fixed"
            else None
        ),
        "hourly_min_cents": known(price(hourly.get("min")), price(card["hourly_min"])),
        "hourly_max_cents": known(price(hourly.get("max")), price(card["hourly_max"])),
        "duration_label": native.get("durationLabel"),
        "experience_level": tier(native.get("tierText")),
        "client_payment_verified": (
            None if client.get("isPaymentVerified") is None else int(client["isPaymentVerified"])
        ),
        "client_reviews": client.get("totalReviews"),
        "premium": None if native.get("premium") is None else int(native["premium"]),
    }


# Fields of a card's server state that a column takes or that only drive the page; any other
# non-empty one is named in unmapped_field. A visitor's card leaves the client empty and says
# isPaymentVerified false of everybody (07.12.2026).
CARD_MAPPED = {
    "uid",
    "ciphertext",
    "title",
    "description",
    "createdOn",
    "publishedOn",
    "type",
    "durationLabel",
    "engagement",
    "amount",
    "hourlyBudget",
    "weeklyBudget",
    "tierText",
    "premium",
    "attrs",
    "client",
    "relevanceEncoded",
    "isApplied",
}
CLIENT_MAPPED = {"isPaymentVerified", "totalReviews", "location"}
WORKLOADS = {"partTime": "part_time", "fullTime": "full_time", "notSure": "not_sure"}


def workload(text):
    """'usnuxt_Engagement_421.partTime' -> 'part_time'; a name not known stays as it is."""
    if not isinstance(text, str) or not text:
        return None
    name = text.rsplit(".", 1)[-1]
    return WORKLOADS.get(name, name)


def brief(card):
    """job_brief of one card, its skills, and the fields no column takes."""
    native = card["data"].get("server_source") or {}
    row = {
        "description": native.get("description") or card["description"] or None,
        "created_at": native.get("createdOn"),
        "workload": workload(native.get("engagement")),
    }
    items: list = [Seen("job_brief", card["job_id"], row, once=True)]
    uids: list = []
    for skill in native.get("attrs") or []:
        uid = str(skill.get("uid") or "")
        if not uid or uid in uids:
            continue
        uids.append(uid)
        name = skill.get("prefLabel") or skill.get("prettyName") or skill.get("freeText")
        items.append(Ref("skill", {"skill_uid": uid, "name": name}))
        items.append(
            Ref(
                "job_brief_skill",
                {"job_id": card["job_id"], "skill_uid": uid, "position": len(uids)},
            )
        )
    client = native.get("client") or {}
    fields = {name: value for name, value in native.items() if name not in CARD_MAPPED}
    fields["client.country"] = (client.get("location") or {}).get("country")
    fields["weeklyBudget"] = (native.get("weeklyBudget") or {}).get("amount") or None
    for name, value in client.items():
        if name not in CLIENT_MAPPED:
            fields["client." + name] = value
    items.extend(unmapped("job_brief", {k: v for k, v in fields.items() if v is not False}))
    return items


def records(data):
    items = []
    where = data.get("search_url") or data.get("category_url")
    for position, card in enumerate(data["cards"], 1):
        row = card_row(card, where, data.get("page"), position)
        items.append(Seen("job", card["job_id"]))
        items.append(Seen("job_card", card["job_id"], row, once=True))
        items.extend(brief(card))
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
