"""Job page (/jobs/~id): the job, its terms, the client block and the page's server state.

read() takes the JSON-LD JobPosting, the visible main text (fields.py) and the server (Nuxt)
job details. A page that says the job is no longer available, or that it is private, is a
version of its own ({"availability": ...}); the earlier versions stay.
"""

import json
import re

from bs4 import BeautifulSoup

from ... import telemetry
from ...kind import Kind
from ...model import ParseError, Record
from ...results import Seen
from ..db.core import saving
from ..fields import FIELD_VERSION, contract_terms, parse_dom_detail
from ..nuxt import state, timestamp
from ..urls import job_link

JOB_UNAVAILABLE = "upwork_job_no_longer_available"
JOB_PRIVATE = "upwork_job_private_listing"
GONE = {JOB_UNAVAILABLE: "no_longer_available", JOB_PRIVATE: "private"}


def _private_page(soup):
    heading = soup.select_one(".unavailable-reason .reason-text h4")
    return (
        heading is not None
        and heading.get_text(" ", strip=True) == "This job is a private listing."
    )


def private_listing(body, url):
    if not isinstance(body, bytes):
        return False
    try:
        job_link(url)
    except ValueError:
        return False
    return _private_page(BeautifulSoup(body, "html.parser"))


def _walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def read(soup, url):
    """The job of a job page (HTML); ParseError JOB_UNAVAILABLE or JOB_PRIVATE when gone."""
    if _private_page(soup):
        raise ParseError(JOB_PRIVATE)
    identity, canonical_url = job_link(url)
    canonical = soup.select_one('link[rel="canonical"]')
    if canonical and job_link(canonical.get("href", ""))[0] != identity:
        raise ParseError("upwork_project_identity_mismatch")
    sources = []
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            payload = json.loads(script.get_text())
        except ValueError:
            continue
        for source in _walk(payload):
            types = source.get("@type", [])
            if "JobPosting" in (
                [types] if isinstance(types, str) else types if isinstance(types, list) else []
            ):
                if source.get("url") and job_link(source["url"])[0] != identity:
                    continue
                sources.append(source)
    main = soup.select_one('main, [role="main"]')
    heading = main.select_one('[data-test="job-title"], h1, h2, h4') if main else None
    title = heading.get_text(" ", strip=True) if heading else None
    visible_title = title
    text = main.get_text("\n", strip=True) if main else ""
    if (
        main is not None
        and not sources
        and not main.select_one('[data-test="job-title"], h1, h2')
        and text.splitlines()[:1] == ["This job is no longer available."]
    ):
        telemetry.check(
            "job_availability",
            "available_job",
            "no_longer_available",
            markers=["This job is no longer available."],
            passed=False,
        )
        raise ParseError(JOB_UNAVAILABLE)
    description, contract = None, ""
    summary = re.search(r"(?m)^Summary\s*$", text)
    end = re.search(
        r"(?m)^(?:Skills and Expertise|Preferred qualifications|Activity on this job|About the client)\s*$",
        text,
    )
    if summary and end and summary.end() < end.start():
        region = text[summary.end() : end.start()].strip()
        boundary = re.search(
            r"(?m)^(?:Featured Job\s*\n\s*)?(?:\$[\d,.]+\s*\n\s*Fixed-price|(?:More than|Less than|Hours to be determined|Not sure|As needed|[\d–—-]).{0,70}\n\s*Hourly)",
            region,
        )
        if boundary:
            description, contract = (
                region[: boundary.start()].strip(),
                region[boundary.start() :].strip(),
            )
    native = sources[0] if sources else {}
    title = native.get("title") or title
    if native.get("description"):
        description = BeautifulSoup(native["description"], "html.parser").get_text("\n", strip=True)
    if not title or not description:
        raise ParseError("upwork_project_detail_missing")
    record = Record(
        id=identity,
        kind="job",
        title=title,
        url=canonical_url,
        description=description,
        published_at=native.get("datePosted"),
        data={
            "source_format": "json_ld+html" if native else "html",
            "source": native,
            "main_text": text,
            "current_terms": contract_terms(contract),
            "scope": "project_detail",
            "detail_complete": bool(native or contract),
            "client_history_expanded": False,
            "attachments_downloaded": False,
        },
    )
    capture = {
        "job_id": identity,
        # JSON-LD can append " - Contract to Hire" to the visible heading.
        # The strict DOM contract checks the actual heading within main_text;
        # retain the distinct native title in Record/source without fabricating it.
        "title": visible_title or title,
        "url": url,
        "main_text": text,
        "method": "hub_http_html",
        "links": (
            [
                {"text": a.get_text(" ", strip=True), "href": a.get("href")}
                for a in main.select("a[href]")
            ]
            if main
            else []
        ),
        "capture_completeness": {
            "expansion_finished": False,
            "unresolved": ["http_no_dynamic_expansion"],
        },
    }
    try:
        normalized = parse_dom_detail(capture, parser_version=FIELD_VERSION, strict_id=False)
    except ValueError:
        pass  # JSON-LD/basic HTML remains valid; missing rich sections stay unknown.
    else:
        record.data.update(
            normalized=normalized, current_terms=contract_terms(normalized["evidence"]["contract"])
        )
    server = server_detail(soup, identity)
    if server is not None:
        record.data["server_detail"] = server
        if record.published_at is None:
            record.published_at = timestamp(server["job"].get("publishTime"))
    return record


def server_detail(soup, identity):
    """The job's server state (vuex.jobDetails), checked to be this job; None without it."""
    root = state(soup)
    if root is None:
        return None
    payload = root.get("vuex", {}).get("jobDetails")
    if payload is None:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("job"), dict):
        raise ParseError("upwork_server_detail_invalid")
    if payload["job"].get("ciphertext") != identity:
        raise ParseError("upwork_server_detail_identity_mismatch")
    # No visitor/auth/session/tracking state. All returned values come from the
    # job response; empty history/applicants is not evidence of a complete list.
    result = {
        key: payload[key]
        for key in (
            "job",
            "buyer",
            "openJobs",
            "similarJobs",
            "workHistory",
            "applicants",
            "sands",
            "enterpriseJobAdditionalInfo",
            "teamUid",
            "isPhoneVerified",
            "clientSignals",
        )
        if key in payload
    }
    result["availability"] = {
        "history_complete": False,
        "applicant_identities_complete": False,
        "attachments_downloaded": False,
        "unresolved": ["server_snapshot_only", "no_authenticated_expansion"],
    }
    for field in ("postedOn", "publishTime", "createdOn"):
        timestamp(payload["job"].get(field))
    return result


def matches(url):
    try:
        job_link(url)
    except ParseError:
        return False
    return True


def parse(body, url):
    job_id, address = job_link(url)
    try:
        record = read(BeautifulSoup(body.decode("utf-8-sig"), "html.parser"), url)
    except ParseError as error:
        if str(error) in GONE:
            return {"job_id": job_id, "url": address, "availability": GONE[str(error)]}
        raise
    terms = record.data.get("current_terms") or {}
    return {
        "job_id": record.id,
        "url": record.url,
        "availability": "available",
        "title": record.title,
        "description": record.description,
        "published_at": record.published_at,
        "contract_model": terms.get("model"),
        "budget": terms.get("budget"),
        "hourly_min": terms.get("hourly_min"),
        "hourly_max": terms.get("hourly_max"),
        "data": record.data,
    }


def records(data):
    if data["availability"] != "available":
        return [
            Seen("job", data["job_id"], {"url": data["url"], "availability": data["availability"]})
        ]
    return [Seen("job", data["job_id"], data)]


save = saving(records)


def complete(data):
    """Unavailable pages are complete; a job page with its contract terms read is complete.

    Client history, applicant identities and attachments are never expanded over HTTP, so
    "complete" means the page itself was read, not every linked fact.
    """
    if data["availability"] != "available":
        return True
    return bool(data["data"].get("detail_complete")) and data["contract_model"] is not None


KIND = Kind(
    kind="job",
    task="detail",
    matches=matches,
    parse=parse,
    save=save,
    leads_to=lambda data: [],
    complete=complete,
)
