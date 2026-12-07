"""Public category pages (/freelance-jobs/<category>/): a sample of the category's jobs.

Upwork shows a public category as "a sample of the N jobs"; its jobs are kept like search
cards (job + job_card, once), and full_catalogue_complete stays False. The collector does not
start from categories (search pages cover all jobs); the kind reads such a page when it is met.
"""

import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from ...kind import Kind
from ...model import ParseError, Record
from ..fields import contract_terms
from ..nuxt import state
from ..urls import category_link, job_link
from . import search

SAMPLE = re.compile(r"Check out a sample of the\s+([\d,]+)\s+.+?jobs posted on Upwork")


def matches(url):
    path = urlsplit(url).path
    return (
        urlsplit(url).hostname in search.DOMAINS
        and bool(re.fullmatch(r"/freelance-jobs/[a-z0-9]+(?:-[a-z0-9]+)*/?", path))
        and path.rstrip("/") != "/freelance-jobs/apply"
    )


def server_category(soup, url, cards):
    """The category's server jobs (Nuxt state) with the visible cards; a sample, not a catalogue."""
    root = state(soup)
    if root is None:
        return cards
    if not isinstance(root.get("path"), str) or root["path"].rstrip("/") != urlsplit(
        url
    ).path.rstrip("/"):
        raise ParseError("upwork_nuxt_category_identity_mismatch")
    data = root.get("data")
    if not isinstance(data, dict):
        raise ParseError("upwork_nuxt_data_missing")
    candidates = [
        value
        for value in data.values()
        if isinstance(value, dict)
        and all(key in value for key in ("jobs", "searchParams", "skillRoute"))
    ]
    if len(candidates) != 1:
        raise ParseError("upwork_nuxt_category_ambiguous")
    payload = candidates[0]
    route = payload["skillRoute"]
    slug = urlsplit(url).path.strip("/").split("/")[-1]
    if (
        not isinstance(route, dict)
        or not isinstance(route.get("params"), dict)
        or route["params"].get("skill") != slug
    ):
        raise ParseError("upwork_nuxt_skill_mismatch")
    jobs = payload["jobs"]
    total = payload.get("totalJobs")
    if (
        not isinstance(jobs, list)
        or type(total) is not int
        or total < 0
        or len(jobs) > total
        or not isinstance(payload["searchParams"], dict)
    ):
        raise ParseError("upwork_nuxt_jobs_invalid")
    visible = {record.id: record for record in cards}
    records = {}
    for position, native in enumerate(jobs, 1):
        if not isinstance(native, dict):
            raise ParseError("upwork_nuxt_job_invalid")
        if not isinstance(native.get("url"), str):
            raise ParseError("upwork_nuxt_job_url_invalid")
        identity, address = job_link(native["url"])
        if native.get("ciphertext") != identity:
            raise ParseError("upwork_nuxt_job_identity_mismatch")
        title, description = native.get("title"), native.get("description")
        if not isinstance(title, str) or not title.strip() or not isinstance(description, str):
            raise ParseError("upwork_nuxt_job_fields_missing")
        record = records.get(identity) or visible.get(identity)
        if record is None:
            record = Record(
                identity,
                "job",
                title,
                address,
                description,
                data={
                    "source_format": "nuxt_json",
                    "scope": "public_category_sample",
                    "detail_complete": False,
                    "current_terms": contract_terms(""),
                    "source": native,
                },
            )
        if identity not in records:
            record.data["server_source"] = native
            record.data["server_appearances"] = []
            record.data["server_context"] = {
                "search_params": payload["searchParams"],
                "skill_route": route,
                "total_jobs": total,
                "total_jobs_without_current": payload.get("totalJobsWithoutCurrent"),
            }
            record.data.update(
                full_catalogue_complete=False, reported_total=total, category_url=url
            )
            # Native monetary fields are retained literally. Backend type/default values
            # do not establish an advertised hourly minimum or publication timestamp.
            record.data["structured"] = {
                key: native[key]
                for key in (
                    "type",
                    "amount",
                    "maxAmount",
                    "createdOn",
                    "renewedOn",
                    "ago",
                    "ontologySkills",
                    "engagement",
                    "durationLabel",
                    "contractorTier",
                )
                if key in native
            }
            if record.description != description:
                record.data["visible_description"] = record.description
                record.description = description
            records[identity] = record
        record.data["server_appearances"].append(
            {"position_on_page": position, "source_path": f"jobs[{position-1}]", "source": native}
        )
    if any(identity not in records for identity in visible):
        raise ParseError("upwork_nuxt_visible_identity_mismatch")
    return list(records.values())


def read(soup, url):
    """The jobs of a public category page."""
    address = category_link(url)
    canonical = soup.select_one('link[rel="canonical"]')
    if canonical and category_link(canonical.get("href", "")) != address:
        raise ParseError("upwork_category_identity_mismatch")
    main = soup.select_one("main")
    sample = SAMPLE.search(main.get_text(" ", strip=True) if main else "")
    if sample is None:
        raise ParseError("upwork_public_category_scope_missing")
    cards = search.html_cards(soup, url)
    for record in cards:
        record.data.update(
            scope="public_category_sample",
            full_catalogue_complete=False,
            reported_total=int(sample[1].replace(",", "")),
            category_url=address,
        )
    jobs = server_category(soup, url, cards)
    if not jobs:
        search.check_empty(soup)
    return jobs


def parse(body, url):
    jobs = read(BeautifulSoup(body.decode("utf-8-sig"), "html.parser"), url)
    return {
        "category_url": category_link(url),
        "reported_total": jobs[0].data.get("reported_total") if jobs else None,
        "cards": [search.card_entry(record) for record in jobs],
    }


records = search.records
save = search.save


def leads_to(data):
    return [card["url"] for card in data["cards"]]


KIND = Kind(
    kind="category",
    task="listing",
    matches=matches,
    parse=parse,
    save=save,
    leads_to=leads_to,
    complete=lambda data: True,
)
