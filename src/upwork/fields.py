"""Upwork text fields: money, contract terms, client facts and price mentions in a description.

Shared by the search card (kinds/search.py) and the job page (kinds/job.py). Pure functions of
visible text: no network, no database.
"""

import re

from .urls import job_id

MONEY = r"\$\s*([\d,]+(?:\.\d+)?)"
DOM_VERSION = "dom-1.1"
FIELD_VERSION = "dom-1.1-restored"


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
    # Below the terms: clients write "Preferred qualifications" in the description too.
    qualification = section_between(
        text.split("\nSummary\n", 1)[1][boundary:],
        "Preferred qualifications",
        ["Activity on this job", "About the client"],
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


def contract_terms(text):
    """Read contract prices from contract/header only, never the project brief."""
    value = terms(text, card=None)
    value["display_symbol"] = value.pop("symbol")
    return value
