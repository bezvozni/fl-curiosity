"""Public Upwork HTML adapter, recovered from saved September/October contracts.

Transport and scheduling belong to the runner. This module only interprets bytes.
"""

import json
import re
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from ..model import BlockedError, Page, ParseError, Record, Request
from .. import telemetry

NAME = "upwork"
DOMAINS = ("www.upwork.com", "upwork.com")
BASE = "https://www.upwork.com"
MONEY = r"\$\s*([\d,]+(?:\.\d+)?)"
DOM_VERSION = "dom-1.1"
FIELD_VERSION = "dom-1.1-restored"
JOB_UNAVAILABLE = "upwork_job_no_longer_available"
JOB_PRIVATE = "upwork_job_private_listing"


def _private_listing(soup):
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
    return _private_listing(BeautifulSoup(body, "html.parser"))


def job_id(value, *, strict=True):
    if not isinstance(value, str):
        raise ValueError("Job ID must be a string")
    m = re.search(r"~(0\d+)" if strict else r"~(\d+)", value)
    if not m:
        raise ValueError("Missing stable job ID")
    return "~" + m[1]


def num(s):
    return float(s.replace(",", "")) if s is not None else None


def match(pattern, text, cast=str):
    m = re.search(pattern, text, re.I)
    return cast(m[1]) if m else None


def money_display(raw):
    if raw is None:
        return None
    m = re.search(MONEY + r"([KMB]?)(\+?)", raw, re.I)
    if not m:
        return None
    suffix = m[2].upper()
    return dict(
        raw=raw,
        value=num(m[1]) * {"": 1, "K": 1000, "M": 1000000, "B": 1000000000}[suffix],
        approximate=bool(suffix or m[3]),
        lower_bound=bool(m[3]),
        currency=None,
        symbol="$",
    )


def terms(text, card=False):
    fixed = (
        re.search(r"Est\. budget:\s*" + MONEY, text)
        if card
        else re.search(MONEY + r"\s*\n\s*Fixed-price", text)
    )
    hourly = (
        re.search(r"Hourly:\s*" + MONEY + r"(?:\s*[-–—]\s*" + MONEY + r")?", text)
        if card
        else re.search(MONEY + r"(?:\s*[-–—]\s*" + MONEY + r")?\s*\n\s*Hourly", text)
    )
    if card is None:
        fixed = re.search(r"Est\. budget:\s*" + MONEY, text, re.I) or re.search(
            MONEY + r"\s*\n\s*Fixed-price", text
        )
        hourly = re.search(
            r"Hourly:\s*" + MONEY + r"(?:\s*[-–—]\s*" + MONEY + r")?", text, re.I
        ) or re.search(MONEY + r"\s*[-–—]\s*" + MONEY + r"\s*\n\s*Hourly", text)
    hourly_model = bool(re.search(r"\bHourly\b", text)) if card is None else "Hourly" in text
    return dict(
        model=(
            "fixed"
            if fixed or re.search("Fixed[ -]price", text, re.I)
            else "hourly" if hourly_model else None
        ),
        budget=num(fixed[1]) if fixed else None,
        hourly_min=num(hourly[1]) if hourly else None,
        hourly_max=num(hourly[2] or hourly[1]) if hourly else None,
        currency=None,
        symbol="$" if fixed or hourly else None,
    )


def client_fields(text, card=False):
    spent = match(r"(\$[\d.,]+[KMB]?\+?)\s+(?:total\s+)?spent", text)
    rating = match(
        r"Rating is ([\d.]+) out of 5" if card else r"([\d.]+) of \d+ reviews?", text, float
    )
    return dict(
        total_spent=money_display(spent),
        rating=rating,
        payment_verified=(
            False
            if re.search(r"Payment unverified|Payment method not verified", text, re.I)
            else (
                True if re.search(r"Payment verified|Payment method verified", text, re.I) else None
            )
        ),
        total_hires=match(r"(\d+) hires?\b", text, int) if not card else None,
        historical_hourly_average=(
            match(MONEY + r"\s*/hr avg hourly rate paid", text, num) if not card else None
        ),
    )


def section_between(text, start, ends):
    if start not in text:
        return None
    value = text.split(start, 1)[1]
    for end in ends:
        value = value.split(end, 1)[0]
    return value.strip()


def provenance(data, source, pointer, digest):
    return dict(
        method=data.get("method", "unknown_dom"),
        observed_at=data.get("observed_at"),
        source_file=str(Path(source).resolve()),
        source_sha256=digest,
        pointer=pointer,
    )


def parse_dom_detail(data, *, parser_version=DOM_VERSION, strict_id=True):
    if data.get("method") not in (
        "authenticated_playwright_dom",
        "chrome_extension_dom",
        "hub_anonymous_playwright_dom",
        "hub_http_html",
    ):
        raise ValueError("Expected a supported browser DOM capture, not web.open")
    ident = job_id(data["job_id"], strict=strict_id)
    if job_id(data["url"], strict=strict_id) != ident:
        raise ValueError("Detail URL identity mismatch")
    text = data["main_text"].replace("\r\n", "\n")
    if data["title"] not in text or "\nSummary\n" not in text or "About the client" not in text:
        raise ValueError("Missing detail identity/sections")
    body = text.split("\nSummary\n", 1)[1].split("Skills and Expertise", 1)[0]
    # Actual UI contract blocks, not monetary mentions within the free-form brief.
    boundaries = list(
        re.finditer(
            r"(?m)^(?:\$[\d,.]+\s*\n\s*Fixed-price|(?:Less than 30 hrs/week|30\+ hrs/week|More than 30 hrs/week|Not Sure|Not sure)\s*\nHourly)\b",
            body,
        )
    )
    if not boundaries:
        raise ValueError("Unknown description/contract boundary; preserve raw and inspect")
    boundary = boundaries[-1].start()
    description = body[:boundary].strip()
    contract = body[boundary:]
    client = text.split("About the client", 1)[1]
    profile = re.split(r"Client.s recent history|Other open jobs|Flag as inappropriate", client)[0]
    history = (
        client.split("Client's recent history", 1)[1]
        .split("Other open jobs", 1)[0]
        .split("Flag as inappropriate", 1)[0]
        if "Client's recent history" in client
        else None
    )
    activity = (
        text.split("Activity on this job", 1)[1].split("About the client", 1)[0]
        if "Activity on this job" in text
        else ""
    )
    units, mentions = price_mentions(description)
    skills = section_between(
        text,
        "Skills and Expertise",
        ["Preferred qualifications", "Activity on this job", "About the client"],
    )
    qualification = section_between(
        text, "Preferred qualifications", ["Activity on this job", "About the client"]
    )
    screening = section_between(
        contract,
        "You will be asked to answer the following questions when submitting a proposal:",
        ["Skills and Expertise"],
    )
    return dict(
        job_id=ident,
        job_uid=data.get("job_uid"),
        title=data["title"],
        url=data["url"].split("?")[0],
        description=description,
        current_terms=terms(contract),
        client=client_fields(profile),
        description_unit_prices=units,
        description_money_evidence=mentions,
        posted_relative_raw=match(r"(?m)^Posted ([^\n]+)", text),
        published_at=None,
        activity=dict(
            job_hires=match(r"Hires:\s*(\d+)", activity, int),
            interviewing=match(r"Interviewing:\s*(\d+)", activity, int),
            proposals=match(r"Proposals:\s*([^\n]+)", activity),
            invites_sent=match(r"Invites sent:\s*(\d+)", activity, int),
            unanswered_invites=match(r"Unanswered invites:\s*(\d+)", activity, int),
            last_viewed_raw=match(r"Last viewed by client:\s*([^\n]+)", activity),
        ),
        skills_raw=skills,
        preferred_qualifications_raw=qualification,
        screening_questions_raw=screening,
        contract_attributes=dict(
            experience_level=match(
                r"(?m)^(Entry Level|Intermediate|Expert)\s*\nExperience Level", contract
            ),
            duration_raw=match(r"(?m)^([^\n]+)\nDuration", contract),
            project_type=match(r"Project Type:\s*([^\n]+)", contract),
        ),
        client_attributes=dict(
            jobs_posted=match(r"(\d+) jobs? posted", profile, int),
            hire_rate_percent=match(r"(\d+)% hire rate", profile, int),
            active_hires=match(r"hires?,\s*(\d+) active", profile, int),
            member_since_raw=match(r"Member since ([^\n]+)", profile),
            phone_verified=True if "Phone number verified" in profile else None,
        ),
        page_links=data.get("links", []),
        capture_completeness=data.get(
            "capture_completeness",
            dict(expansion_finished=False, unresolved=["legacy_visible_snapshot_only"]),
        ),
        client_history_raw=history,
        history_complete=False,
        job_payment_amount=None,
        evidence=dict(contract=contract, client_profile=profile, activity=activity),
        parser_version=parser_version,
    )


def parse_dom_card(card, *, parser_version=DOM_VERSION, strict_id=True):
    # Limit terms/client extraction to header, so description/history prices cannot leak in.
    header = card["raw_text"].split("\n\n", 1)[0]
    return dict(
        job_id=job_id(card.get("job_id") or card["url"], strict=strict_id),
        job_uid=card.get("job_uid"),
        title=card["title"],
        url=card["url"],
        description=card.get("description"),
        current_terms=terms(header, True),
        client=client_fields(header, True),
        posted_relative_raw=match(r"^Posted ([^\n·]+)", header),
        published_at=None,
        position=card.get("position"),
        page=card.get("page"),
        parser_version=parser_version,
    )


def price_mentions(description):
    result = []
    pattern = (
        MONEY
        + r"(?:\s*[–—-]\s*\$?\s*([\d,]+(?:\.\d+)?))?(?:\s*USD)?\s*(?:per\s+|/|a\s+|each\s+)((?:(?:completed|finished|original)\s+)?(?:video|project|package|month|hour|minute|ad|clip|reel)s?)\b"
    )
    for m in re.finditer(pattern, description, re.I):
        context = description[max(0, m.start() - 50) : min(len(description), m.end() + 100)]
        prefix = description[max(0, m.start() - 35) : m.start()].lower()
        qualifier = (
            "up_to"
            if re.search(r"up to\s*$", prefix)
            else (
                "starting_from"
                if re.search(r"(?:starting )?from\s*$", prefix)
                else "range" if m[2] else "quoted_amount"
            )
        )
        result.append(
            {
                "amount_min": num(m[1]),
                "amount_max": num(m[2]) if m[2] else num(m[1]),
                "unit_raw": m[3],
                "qualifier": qualifier,
                "display_symbol": "$",
                "currency": "USD" if "USD" in m[0] else None,
                "evidence": m[0],
                "context": context,
            }
        )
    mentions = []
    for m in re.finditer(MONEY, description):
        mentions.append(
            description[max(0, m.start() - 65) : min(len(description), m.end() + 100)].strip()
        )
    return result, mentions


def start_url(query=""):
    if not query:
        return BASE + "/freelance-jobs/"
    if query.startswith("category:"):
        slug = query.removeprefix("category:")
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
            raise ParseError("invalid_upwork_category_slug")
        return BASE + "/freelance-jobs/" + slug + "/"
    return BASE + "/nx/search/jobs/?" + urlencode({"sort": "recency", "q": query, "page": 1})


def job_link(value):
    parsed = urlsplit(urljoin(BASE, value))
    match = re.fullmatch(r"/(?:jobs|freelance-jobs/apply)/(?:[^/]*_)?(~\d+)/?", parsed.path)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in DOMAINS
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or not match
    ):
        raise ParseError("invalid_upwork_job_url")
    return match[1], BASE + "/jobs/" + match[1]


def _walk(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk(child)


def _number(value):
    return float(value.replace(",", "")) if value is not None else None


def _terms(text):
    """Read contract prices from contract/header only, never the project brief."""
    value = terms(text, card=None)
    value["display_symbol"] = value.pop("symbol")
    return value


def _card(card):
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
            "current_terms": _terms(card.get("contract_text", header)),
            "scope": "listing_card",
            "detail_complete": False,
            "normalized": fields,
        },
    )


def _category_link(value):
    parts = urlsplit(urljoin(BASE, value))
    if (
        parts.scheme != "https"
        or parts.hostname not in DOMAINS
        or parts.username
        or parts.password
        or parts.port not in (None, 443)
        or parts.query
        or parts.fragment
        or not re.fullmatch(r"/freelance-jobs/[a-z0-9]+(?:-[a-z0-9]+)*/?", parts.path)
        or parts.path.rstrip("/") == "/freelance-jobs/apply"
    ):
        raise ParseError("invalid_upwork_category_url")
    return BASE + parts.path.rstrip("/") + "/"


def _directory(soup, url):
    """A directory discovers category requests; it contains no job records."""
    main = soup.select_one("main")
    heading = main.select_one("h1") if main else None
    if heading is None or heading.get_text(" ", strip=True) != "Find the best freelance jobs":
        raise ParseError("upwork_directory_contract_missing")
    categories = []
    seen = set()
    for anchor in main.select(
        'a.links-list-anchor[href], a[data-test="pathfinder-item-link"][href]'
    ):
        target = _category_link(anchor["href"])
        if target not in seen:
            seen.add(target)
            categories.append(Request(url=target))
    if not categories:
        raise ParseError("upwork_directory_categories_missing")
    return Page(records=[], followups=categories)


def _next(soup, url):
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
        return Request(url=target)
    return None


def _detail(soup, url):
    if _private_listing(soup):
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
    result = Page(
        records=[
            Record(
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
                    "current_terms": _terms(contract),
                    "scope": "project_detail",
                    "detail_complete": bool(native or contract),
                    "client_history_expanded": False,
                    "attachments_downloaded": False,
                },
            )
        ],
        followups=[],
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
        result.records[0].data.update(
            normalized=normalized, current_terms=_terms(normalized["evidence"]["contract"])
        )
    from .server_data import detail, timestamp

    server = detail(soup, identity)
    if server is not None:
        result.records[0].data["server_detail"] = server
        if result.records[0].published_at is None:
            result.records[0].published_at = timestamp(server["job"].get("publishTime"))
    return result


def _server_category(soup, url, cards):
    """Project actual server jobs; a public category remains a sample."""
    script = soup.find("script", id="__NUXT_DATA__", type="application/json")
    if script is None:
        return cards
    from .nuxt import decode

    root = decode(script.get_text())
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
                    "current_terms": _terms(""),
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


def parse(body: bytes, url: str, kind="listing"):
    text = body.decode("utf-8-sig")
    if text.lstrip().startswith("{"):
        try:
            saved = json.loads(text)
        except ValueError as error:
            raise ParseError("upwork_invalid_saved_json") from error
        if isinstance(saved.get("cards"), list):
            records = [_card(card) for card in saved["cards"]]
            if not records:
                raise ParseError("upwork_saved_cards_empty")
            return Page(
                records=records, followups=[Request(url=r.url, kind="detail") for r in records]
            )
        if (
            saved.get("kind") == "detail"
            or (
                kind == "detail"
                and saved.get("method")
                in (
                    "authenticated_playwright_dom",
                    "chrome_extension_dom",
                    "hub_anonymous_playwright_dom",
                )
            )
        ) and saved.get("main_text"):
            if saved.get("method") in (
                "authenticated_playwright_dom",
                "chrome_extension_dom",
                "hub_anonymous_playwright_dom",
            ):
                try:
                    fields = parse_dom_detail(saved, parser_version=FIELD_VERSION, strict_id=False)
                    identity, address = job_link(saved.get("url") or url)
                    if job_link(url)[0] != identity:
                        raise ParseError("upwork_project_identity_mismatch")
                except (ValueError, KeyError, TypeError) as error:
                    raise ParseError("upwork_saved_detail_invalid") from error
                return Page(
                    records=[
                        Record(
                            id=identity,
                            kind="job",
                            title=fields["title"],
                            url=address,
                            description=fields["description"],
                            data={
                                "source_format": "historical_dom_capture",
                                "source": saved,
                                "normalized": fields,
                                "current_terms": fields["current_terms"],
                                "scope": "project_detail",
                                "detail_complete": True,
                                "client_history_expanded": False,
                                "attachments_downloaded": False,
                            },
                        )
                    ],
                    followups=[],
                )
            # Reuse the same HTML contract for historical browser captures.
            import html

            escaped = "<br>".join(html.escape(line) for line in saved["main_text"].splitlines())
            page = (
                "<main><h1>"
                + html.escape(saved["title"])
                + "</h1><div>"
                + escaped
                + "</div></main>"
            )
            result = _detail(BeautifulSoup(page, "html.parser"), saved.get("url") or url)
            result.records[0].data["source_format"] = "historical_dom_capture"
            result.records[0].data["source"] = saved
            return result
        raise ParseError("upwork_unrecognized_saved_json")
    soup = BeautifulSoup(text, "html.parser")
    title = soup.title.get_text(" ", strip=True).lower() if soup.title else ""
    challenge_titles = (
        "challenge - upwork",
        "just a moment...",
        "just a moment…",
        "access denied",
    )
    markers = (["title=" + title] if title in challenge_titles else []) + [
        "#" + identity
        for identity in ("challenge-running", "challenge-form", "cf-challenge-running")
        if soup.find(id=identity) is not None
    ]
    telemetry.check(
        "upwork_page_access",
        "no_challenge",
        "challenge" if markers else "no_challenge",
        markers=markers,
        passed=not markers,
    )
    if markers:
        raise BlockedError("upwork_browser_challenge")
    if kind == "detail":
        return _detail(soup, url)
    if urlsplit(url).path.rstrip("/") == "/freelance-jobs":
        return _directory(soup, url)
    public_category = bool(
        re.fullmatch(r"/freelance-jobs/[a-z0-9]+(?:-[a-z0-9]+)*/?", urlsplit(url).path)
    )
    if public_category:
        _category_link(url)
        canonical = soup.select_one('link[rel="canonical"]')
        if canonical and _category_link(canonical.get("href", "")) != _category_link(url):
            raise ParseError("upwork_category_identity_mismatch")
        main = soup.select_one("main")
        sample = re.search(
            r"Check out a sample of the\s+([\d,]+)\s+.+?jobs posted on Upwork",
            main.get_text(" ", strip=True) if main else "",
        )
        if sample is None:
            raise ParseError("upwork_public_category_scope_missing")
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
            '[data-test="job-description-text"], [data-test="job-description"], [data-qa="job-description"], .job-description'
        )
        native_url = urljoin(url, anchor["href"])
        raw_text = element.get_text("\n", strip=True)
        contract_text = (
            raw_text.split(description.get_text("\n", strip=True), 1)[0]
            if description and description.get_text(strip=True)
            else raw_text
        )
        record = _card(
            {
                "title": anchor.get_text(" ", strip=True),
                "url": address,
                "description": description.get_text(" ", strip=True) if description else None,
                "raw_text": raw_text,
                "contract_text": contract_text,
                "source_html": str(element),
                "native_url": native_url,
            }
        )
        if public_category:
            record.data.update(
                scope="public_category_sample",
                full_catalogue_complete=False,
                reported_total=int(sample[1].replace(",", "")),
                category_url=_category_link(url),
            )
        cards.append(record)
    if public_category:
        cards = _server_category(soup, url, cards)
    elif urlsplit(url).path.rstrip("/") == "/nx/search/jobs":
        from .server_data import search

        cards = search(soup, url, cards)
    if not cards:
        empty = soup.select_one('[data-test="no-results"], [data-test="no-jobs"]')
        if empty is None:
            raise ParseError("upwork_listing_contract_missing")
        telemetry.check(
            "upwork_empty_listing",
            "explicit_empty_marker",
            "explicit_empty_marker",
            markers=['data-test="' + empty["data-test"] + '"'],
        )
    followups = [
        Request(
            url=(
                (
                    r.data["source"].get("native_url")
                    or urljoin(url, r.data["source"].get("url", r.url))
                )
                if public_category
                else r.url
            ),
            kind="detail",
        )
        for r in cards
    ]
    next_page = _next(soup, url)
    if next_page:
        followups.append(next_page)
    return Page(records=cards, followups=followups)
