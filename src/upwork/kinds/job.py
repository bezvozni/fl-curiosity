"""Job page (/jobs/~id): the job, its terms, the client block and the page's server state.

read() takes the JSON-LD JobPosting, the visible main text (fields.py) and the server (Nuxt)
job details. A page that says the job is no longer available (or the topic page Upwork sends a
removed job to), or that it is private, is a
version of its own ({"availability": ...}); the earlier versions stay.
"""

import json
import re

from bs4 import BeautifulSoup

from collector.kind import Kind
from collector.model import ParseError, Record
from collector.storage import Ref, Seen, flag, saving, unmapped
from ..countries import country_code
from ..fields import FIELD_VERSION, contract_terms, parse_dom_detail
from ..nuxt import state, timestamp
from ..urls import job_link, section_link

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
    if canonical and section_link(canonical.get("href", "")):
        raise ParseError(JOB_UNAVAILABLE)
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
    # The visible heading: JSON-LD appends " - Contract to Hire" to it (issue #145).
    title = title or native.get("title")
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


# Keys of vuex.jobDetails that only drive the page or speak of the visitor (real pages of
# 07.12.2026); a key neither here nor in PAYLOAD is new, and unmapped_field names it.
PAGE_ONLY = {
    "acceptTermsPreferenceLoaded",
    "aiInterviewJoinLimitReached",
    "aiInterviewLinkSent",
    "aiInterviewModalPrimaryAction",
    "aiInterviewPracticeJoinLimitReached",
    "aiInterviewRoomId",
    "aiInterviewStatus",
    "aiInterviewStream",
    "applicationContext",
    "auth",
    "bonusConnectsContractAmount",
    "bonusConnectsInterviewAmount",
    "cache",
    "connects",
    "currentUserInfo",
    "errorResponse",
    "hasAcceptedFreelancerTerms",
    "hasCompletedInterview",
    "hireMeNowTs",
    "isAIInterviewApplyModalShown",
    "isApplyBlocked",
    "isClientSignalsTreatment",
    "jobSlug",
    "prefillWith",
    "profileMatchServiceUid",
    "proposalPermissions",
    "seo",
    "submitProposalGate",
    "submitProposalGateLoaded",
    "upworkNowCtaResolved",
    "upworkNowFastFollowsTreatment",
    "upworkNowTreatment",
    "videoInterviewHelpModalSmfUid",
}
PAYLOAD = (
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
    result = {key: payload[key] for key in PAYLOAD if key in payload}
    unknown = {
        key: value
        for key, value in payload.items()
        if key not in PAGE_ONLY and key not in PAYLOAD and value not in (None, False, "", [], {})
    }
    if unknown:
        result["unknown"] = unknown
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


TIERS = {1: "entry", 2: "intermediate", 3: "expert"}
TYPES: dict[object, str] = {1: "fixed", 2: "hourly"}
# More allowed countries than this means "anywhere", not a restriction.
WORLDWIDE = 100


def cents(value):
    """Dollars (number or numeric text) as integer cents; None stays None."""
    if isinstance(value, dict):
        value = value.get("amount")
    if value is None or value == "":
        return None
    return round(float(value) * 100)


def known(*values):
    """The first value that is not None: a real 0 is kept, unlike ``a or b``."""
    return next((value for value in values if value is not None), None)


def price(value):
    """A budget or rate in cents; Upwork's 0 means "not given" (an hourly job without a
    range has hourlyBudget min 0, max 0; seen on real search pages, 07.12.2026)."""
    amount = cents(value)
    return amount or None


def experience(value):
    if isinstance(value, int):
        return TIERS.get(value)
    if isinstance(value, str) and value.lower() in ("entry level", "entry"):
        return "entry"
    if isinstance(value, str) and value.lower() in ("intermediate", "expert"):
        return value.lower()
    return None


def lines(text, column):
    """List rows of a visible text block, one non-empty line each (None: no block)."""
    if not isinstance(text, str):
        return []
    rows = [line.strip() for line in text.splitlines() if line.strip()]
    return [{"position": n, column: line} for n, line in enumerate(rows, 1)]


# The client's preferences the page gives as lists or notes: field of job.qualifications -> kind.
REQUIREMENTS = {
    "countries": "country",
    "regions": "region",
    "states": "state",
    "timezones": "timezone",
    "languages": "language",
    "location": "location",
    "locations": "location",
    "localDescription": "location_note",
    "localFlexibilityDescription": "location_flexibility",
}


def plain(value):
    """A value of the page's data as text: a named thing by its name, any other with all it says."""
    if isinstance(value, dict):
        said = {key: plain(item) for key, item in value.items() if key not in ("id", "uid")}
        said = {key: text for key, text in said.items() if text}
        if set(said) == {"name"}:
            return said["name"]
        return "; ".join(f"{key}: {text}" for key, text in said.items()) or None
    if isinstance(value, list):
        return ", ".join(text for text in map(plain, value) if text) or None
    if value is None or isinstance(value, bool) or value == "":
        return None
    return str(value)


def requirements(rules):
    """job_requirement rows of job.qualifications."""
    rows: list = []
    for field, kind in REQUIREMENTS.items():
        value = rules.get(field)
        for item in value if isinstance(value, list) else [value]:
            text = plain(item)
            # The notes come as "0" where the client wrote none (unmapped_field, 27.12.2026).
            if text and not (kind.startswith("location_") and text == "0"):
                rows.append({"position": len(rows) + 1, "kind": kind, "value": text})
    return rows


def similar(job_id, jobs):
    """similar_job and job_similar rows of the jobs a job page shows as similar."""
    items: list = []
    for position, item in enumerate(jobs or [], 1):
        identity = item.get("ciphertext") if isinstance(item, dict) else None
        if not identity:
            continue
        contract = TYPES.get(item.get("type"))
        row = {
            "similar_job_id": identity,
            "title": item.get("title"),
            "description": item.get("description"),
            "contract_type": contract,
            "budget_cents": price(item.get("amount")) if contract == "fixed" else None,
            "hourly_min_cents": price(item.get("hourlyBudgetMin")),
            "hourly_max_cents": price(item.get("hourlyBudgetMax")),
            "experience_level": experience(item.get("contractorTier")),
            "duration_label": item.get("durationLabel"),
            "workload": item.get("engagement"),
            "created_at": item.get("createdOn"),
        }
        items.append(Ref("similar_job", row))
        link = {"job_id": job_id, "similar_job_id": identity, "position": position}
        items.append(Ref("job_similar", link))
    return items


def tool_name(item):
    if isinstance(item, str):
        return item or None
    if isinstance(item, dict):
        return item.get("name") or item.get("prefLabel") or item.get("label")
    return None


# Fields of the job page's server state that columns above take or that only drive the
# page (ids, UI flags); any other non-empty field is named in unmapped_field for a parser
# fix (issue #141). questions and deadline come empty to a visitor so far.
MAPPED = {
    "job": {
        "budget",
        "category",
        "categoryGroup",
        "ciphertext",
        "clientActivity",
        "contractorTier",
        "deadline",
        "deliverables",
        "description",
        "durationLabel",
        "engagementDuration",
        "extendedBudgetInfo",
        "isContractToHire",
        "numberOfPositionsToHire",
        "postedOn",
        "publishTime",
        "qualifications",
        "segmentationData",
        "title",
        "tools",
        "type",
        "uid",
        "wasRenewed",
        "workload",
        "hiringNow",
        "status",
        "createdOn",
        "access",
        "annotations",
        "durationIdV3",
        "hideBudget",
        "notSureExperienceLevel",
        "notSureFreelancersToHire",
        "notSureProjectDuration",
    },
    "buyer": {
        "isEnterprise",
        "isPaymentMethodVerified",
        "isTopClient",
        "stats",
        "location",
        "company",
    },
    "qualifications": {
        "minJobSuccessScore",
        "minOdeskHours",
        "prefEnglishSkill",
        "risingTalent",
        "shouldHavePortfolio",
        "localMarket",
        "locationCheckRequired",
        "minHoursWeek",
        "type",
        *REQUIREMENTS,
    },
}


def unmapped_fields(server):
    """unmapped_field rows for what the job page had and no column takes."""
    job = server.get("job") or {}
    buyer = server.get("buyer") or {}
    fields = {}
    for name, block in (
        ("job", job),
        ("buyer", buyer),
        ("qualifications", job.get("qualifications") or {}),
    ):
        for key, value in block.items():
            if key not in MAPPED[name]:
                fields[f"{name}.{key}"] = value
    for key in ("workHistory", "openJobs", "clientSignals", "teamUid"):
        fields[key] = server.get(key)
    for key in ("applicants", "enterpriseJobAdditionalInfo"):
        fields[key] = server.get(key)
    for key, value in (server.get("unknown") or {}).items():
        fields["jobDetails." + key] = value
    company = buyer.get("company") or {}
    for key in ("companyId", "name"):
        fields["buyer.company." + key] = company.get(key)
    return unmapped("job", fields)


def columns(data):
    """job_version columns, lookup rows and lists of one available job page."""
    page = data["data"]
    server = page.get("server_detail") or {}
    job = server.get("job") or {}
    buyer = server.get("buyer") or {}
    stats = buyer.get("stats") or {}
    location = buyer.get("location") or {}
    company = buyer.get("company") or {}
    activity = job.get("clientActivity") or {}
    rules = job.get("qualifications") or {}
    budget = job.get("extendedBudgetInfo") or {}
    seen = page.get("normalized") or {}
    client = seen.get("client") or {}
    client_more = seen.get("client_attributes") or {}
    visible = seen.get("activity") or {}
    ld = page.get("source") or {}
    contract = TYPES.get(job.get("type")) or data["contract_model"]
    category = job.get("category") or {}
    group = job.get("categoryGroup") or {}
    refs = []
    if category.get("urlSlug"):
        refs.append(
            Ref(
                "category",
                {
                    "category_slug": category["urlSlug"],
                    "name": category.get("name"),
                    "group_slug": group.get("urlSlug"),
                    "group_name": group.get("name"),
                },
            )
        )
    sands = server.get("sands") or {}
    skills: list = []
    for item in [*(sands.get("ontologySkills") or []), *(sands.get("additionalSkills") or [])]:
        uid = item.get("uid") or item.get("id")
        if not uid or any(row["skill_uid"] == str(uid) for row in skills):
            continue
        refs.append(Ref("skill", {"skill_uid": str(uid), "name": item.get("name")}))
        skills.append(
            {"position": len(skills) + 1, "skill_uid": str(uid), "relevance": item.get("relevance")}
        )
    countries = (ld.get("applicantLocationRequirements") or {}).get("name") or []
    if isinstance(countries, str):
        countries = [countries]
    # Upwork lists every country when the job is open worldwide: only a short list restricts.
    if len(countries) > WORLDWIDE:
        countries = []
    spent = client.get("total_spent") or {}
    segments = [
        {
            "position": n,
            "name": item.get("name"),
            "label": item.get("label"),
            "type": item.get("type"),
            "value": item.get("value"),
        }
        for n, item in enumerate(
            (item for item in job.get("segmentationData") or [] if isinstance(item, dict)), 1
        )
    ]
    tools = [
        {"position": n, "name": name}
        for n, name in enumerate(
            (tool_name(item) for item in job.get("tools") or [] if tool_name(item)), 1
        )
    ]
    offset = location.get("offsetFromUtcMillis")
    row = {
        "availability": "available",
        "url": data["url"],
        "job_uid": int(job["uid"]) if str(job.get("uid") or "").isdigit() else None,
        "title": data["title"],
        "description": data["description"],
        "posted_at": job.get("postedOn") or ld.get("datePosted"),
        "published_at": job.get("publishTime") or data["published_at"],
        "renewed": flag(job.get("wasRenewed")),
        "contract_type": contract,
        "budget_cents": (
            known(price(job.get("budget")), price(data["budget"])) if contract == "fixed" else None
        ),
        "hourly_min_cents": known(price(budget.get("hourlyBudgetMin")), price(data["hourly_min"])),
        "hourly_max_cents": known(price(budget.get("hourlyBudgetMax")), price(data["hourly_max"])),
        "currency": (job.get("budget") or {}).get("currencyCode") or "USD",
        "duration_label": job.get("durationLabel")
        or (job.get("engagementDuration") or {}).get("label"),
        "duration_weeks": (job.get("engagementDuration") or {}).get("weeks"),
        "workload": job.get("workload"),
        "experience_level": experience(job.get("contractorTier"))
        or experience((seen.get("contract_attributes") or {}).get("experience_level")),
        "positions_to_hire": job.get("numberOfPositionsToHire"),
        "contract_to_hire": flag(job.get("isContractToHire")),
        "category_slug": category.get("urlSlug"),
        "occupation": (sands.get("occupation") or {}).get("prefLabel"),
        "proposals": activity.get("totalApplicants"),
        "proposals_range": visible.get("proposals"),
        "interviewing": activity.get("totalInvitedToInterview", visible.get("interviewing")),
        "invites_sent": activity.get("invitationsSent", visible.get("invites_sent")),
        "unanswered_invites": activity.get("unansweredInvites", visible.get("unanswered_invites")),
        "hired": activity.get("totalHired", visible.get("job_hires")),
        "client_last_active_at": activity.get("lastBuyerActivity"),
        "client_country": location.get("country"),
        "client_country_code": country_code(location.get("country")),
        "client_city": location.get("city"),
        "client_timezone": location.get("countryTimezone"),
        "client_payment_verified": flag(
            buyer.get("isPaymentMethodVerified", client.get("payment_verified"))
        ),
        "client_phone_verified": flag(server.get("isPhoneVerified")),
        "client_spent_cents": known(cents(stats.get("totalCharges")), cents(spent.get("value"))),
        "client_rating": stats.get("score", client.get("rating")),
        "client_reviews": stats.get("feedbackCount"),
        "client_hires": stats.get("totalJobsWithHires", client.get("total_hires")),
        "client_active_hires": stats.get("activeAssignmentsCount", client_more.get("active_hires")),
        "client_member_since": company.get("contractDate") or client_more.get("member_since_raw"),
        "client_company_size": (company.get("profile") or {}).get("size"),
        "client_industry": (company.get("profile") or {}).get("industry") or None,
        "client_is_enterprise": flag(buyer.get("isEnterprise")),
        "client_is_top": flag(buyer.get("isTopClient")),
        "min_job_success_score": rules.get("minJobSuccessScore"),
        "min_hours": rules.get("minOdeskHours"),
        "min_hours_week": rules.get("minHoursWeek"),
        "english_level": rules.get("prefEnglishSkill"),
        "rising_talent": flag(rules.get("risingTalent")),
        "portfolio_required": flag(rules.get("shouldHavePortfolio")),
        "local_market": flag(rules.get("localMarket")),
        "location_check_required": flag(rules.get("locationCheckRequired")),
        "deadline": job.get("deadline") if isinstance(job.get("deadline"), str) else None,
        "hiring_now": flag(job.get("hiringNow")),
        "job_status": job.get("status") if type(job.get("status")) is int else None,
        "client_hours": stats.get("hoursCount"),
        "client_assignments": stats.get("totalAssignments"),
        "client_utc_offset_minutes": offset // 60000 if type(offset) is int else None,
    }
    refs.extend(unmapped_fields(server))
    lists = {
        "job_question": lines(seen.get("screening_questions_raw"), "question"),
        "job_qualification": lines(seen.get("preferred_qualifications_raw"), "text"),
        "job_requirement": requirements(rules),
        "job_deliverable": lines(job.get("deliverables"), "text"),
        "job_skill": skills,
        "job_segment": segments,
        "job_tool": tools,
        "job_allowed_country": [{"country": name} for name in dict.fromkeys(countries)],
    }
    return refs, row, lists


def records(data):
    if data["availability"] != "available":
        row = {"availability": data["availability"], "url": data["url"]}
        return [Seen("job", data["job_id"], row)]
    refs, row, lists = columns(data)
    alike = (data["data"].get("server_detail") or {}).get("similarJobs")
    return [*refs, Seen("job", data["job_id"], row, lists), *similar(data["job_id"], alike)]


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
