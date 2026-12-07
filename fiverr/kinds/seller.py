"""Seller profile: the seller's data and the gigs the profile declares (gigsData, or gigs).

Each gig page leads here; the profile leads to its gigs and to the first page of all the
seller's reviews (kinds/reviews.py). Review and navigation links are never taken as gigs.
"""

from datetime import datetime, timezone
from urllib.parse import urlsplit

from ...model import ParseError
from ...results import Ref, Seen, unmapped
from ...results import saving
from ..discovery import DiscoveryResult, Gig, native_id, unique_gigs
from ..parsing.page import _decode
from ...kind import Kind
from ..urls import gig_url, public_url, seller_reviews_url, seller_url


def matches(url):
    try:
        seller_url(url)
    except ParseError:
        return False
    return True


def decode(body, url):
    """The profile's server JSON; the page must be this seller's.

    An agency owner's profile redirects to /agencies/<slug> (seen 07.12.2026): that page is
    still the requested seller when its username says so, and lists the gigs in "gigs".
    """
    if isinstance(body, dict):
        return body
    data, _, canonical = _decode(body)
    path = urlsplit(public_url(canonical)).path if canonical else None
    if path and path != urlsplit(public_url(url)).path:
        username = urlsplit(url).path.strip("/").casefold()
        user = (data.get("seller") or {}).get("user") or {}
        names = {str(data.get("username") or "").casefold(), str(user.get("name") or "").casefold()}
        if not path.startswith("/agencies/") or username not in names:
            raise ParseError("discovery_document_identity_mismatch")
    return data


def parse(body, url):
    url = seller_url(url)
    data = decode(body, url)
    seller = data.get("seller")
    rows = data.get("gigsData")
    if rows is None:
        rows = data.get("gigs")
    if (
        not isinstance(seller, dict)
        or not isinstance(seller.get("user"), dict)
        or not seller["user"].get("id")
        or not isinstance(rows, list)
    ):
        raise ParseError("discovery_unknown_seller_schema")
    gigs = []
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ParseError("discovery_invalid_seller_gig")
        target = gig_url(row.get("gig_url"))
        if target.rsplit("/", 1)[0].casefold() != url.split("?", 1)[0].casefold():
            raise ParseError("discovery_seller_gig_owner_mismatch")
        title = row.get("title")
        if title is not None and not isinstance(title, str):
            raise ParseError("discovery_invalid_seller_gig_title")
        gigs.append(
            {
                "gig_id": native_id(row.get("gig_id", row.get("id"))),
                "url": target,
                "title": title,
                "evidence": f"gigsData[{index}]",
            }
        )
    count = seller.get("approvedGigsCount")
    return {
        "url": url,
        "username": urlsplit(url).path.strip("/"),
        "seller_id": int(seller["user"]["id"]),
        "seller": seller,
        "gigs": gigs,
        "approved_gigs": count if type(count) is int else None,
    }


def flag(value):
    return None if value is None else int(bool(value))


def moment(value):
    """A Fiverr time (unix seconds or milliseconds) as ISO 8601 UTC; None stays None."""
    if type(value) is not int:
        return None
    if value > 10**11:
        value //= 1000
    return datetime.fromtimestamp(value, timezone.utc).isoformat()


# Profile fields that have a column or a list of their own; the rest is named in unmapped_field
# (results.unmapped) for a parser fix, never kept as JSON (issue #141).
KNOWN = {
    "user",
    "description",
    "oneLinerTitle",
    "sellerLevel",
    "isPro",
    "isVerified",
    "isActive",
    "isHighlyResponsive",
    "isOnVacation",
    "agency",
    "isSelfIdentifiedAsAgency",
    "responseTime",
    "rating",
    "hourlyRate",
    "approvedGigsCount",
    "completedOrdersCount",
    "portfolios",
    "introVideo",
    "activeStructuredSkills",
    "certifications",
    "activeEducations",
    "workExperiences",
    "gigs",
    "vacation",
    "gigCategories",
    "proSubCategories",
}


def columns(data):
    """seller_version columns, lookup rows and lists of one seller profile."""
    profile = data["seller"]
    user = profile.get("user") or {}
    address = user.get("address") or {}
    rating = profile.get("rating") or {}
    refs = []
    skills = []
    for item in profile.get("activeStructuredSkills") or []:
        if not item.get("id"):
            continue
        refs.append(Ref("skill", {"skill_id": item["id"], "name": item.get("name")}))
        skills.append(
            {
                "position": len(skills) + 1,
                "skill_id": item["id"],
                "level": item.get("level"),
                "verified": flag(item.get("verified")),
            }
        )
    languages = {}
    for item in user.get("languages") or []:
        if item.get("code"):
            languages[item["code"]] = item.get("level")
    experience = (profile.get("workExperiences") or {}).get("nodes") or []
    tail = {
        key: value
        for key, value in profile.items()
        if key not in KNOWN and value not in (None, [], {}, "")
    }
    row = {
        "seller_id": data["seller_id"],
        "display_name": (user.get("profile") or {}).get("displayName"),
        "one_liner": profile.get("oneLinerTitle"),
        "description": profile.get("description"),
        "country_code": address.get("countryCode"),
        "country": address.get("countryName"),
        "timezone": (user.get("localization") or {}).get("timezone"),
        "joined_at": moment(user.get("joinedAt")),
        "level": profile.get("sellerLevel"),
        "is_pro": flag(profile.get("isPro")),
        "is_verified": flag(profile.get("isVerified")),
        "is_active": flag(profile.get("isActive")),
        "is_highly_responsive": flag(profile.get("isHighlyResponsive")),
        "is_on_vacation": flag(profile.get("isOnVacation")),
        "is_agency": flag(profile.get("agency") or profile.get("isSelfIdentifiedAsAgency")),
        "response_time_hours": (profile.get("responseTime") or {}).get("inHours"),
        "rating": rating.get("score"),
        "ratings_count": rating.get("count"),
        "hourly_rate_cents": (profile.get("hourlyRate") or {}).get("priceInCents"),
        "approved_gigs": data["approved_gigs"],
        "completed_orders": profile.get("completedOrdersCount"),
        "portfolio_projects": (profile.get("portfolios") or {}).get("totalCount"),
        "profile_image_url": user.get("profileImageUrl"),
        "intro_video_url": (profile.get("introVideo") or {}).get("url"),
    }
    refs.extend(unmapped("seller", {"seller." + key: value for key, value in tail.items()}))
    lists = {
        "seller_language": [
            {"language_code": code, "level": level} for code, level in languages.items()
        ],
        "seller_skill": skills,
        "seller_certification": [
            {
                "position": n,
                "name": item.get("certificationName"),
                "issuer": item.get("receivedFrom"),
                "year": item.get("year"),
            }
            for n, item in enumerate(profile.get("certifications") or [], 1)
        ],
        "seller_education": [
            {
                "position": n,
                "school": item.get("school"),
                "degree": item.get("degree"),
                "degree_title": item.get("degreeTitle"),
                "country_code": item.get("countryCode"),
                "to_year": item.get("toYear"),
            }
            for n, item in enumerate(profile.get("activeEducations") or [], 1)
        ],
        "seller_work_experience": [
            {
                "position": n,
                "company": (item.get("company") or {}).get("name"),
                "title": item.get("title"),
                "employment_type": item.get("employmentType"),
                "started_at": moment(item.get("startDate")),
                "ended_at": moment(item.get("endDate")),
                "is_current": flag(item.get("currentJob")),
                "description": item.get("description"),
            }
            for n, item in enumerate(experience, 1)
        ],
        "seller_gig": [
            {"position": n, "gig_id": int(gig["gig_id"])} for n, gig in enumerate(data["gigs"], 1)
        ],
    }
    return refs, row, lists


def records(data):
    refs, row, lists = columns(data)
    return [*refs, Seen("seller", data["username"], row, lists)]


save = saving(records)


def leads_to(data):
    return [*(gig["url"] for gig in data["gigs"]), seller_reviews_url(data["seller_id"])]


def complete(data):
    return data["approved_gigs"] is None or data["approved_gigs"] <= len(data["gigs"])


KIND = Kind("seller", "detail", matches, parse, save, leads_to, complete)


# Discovery


def parse_seller(body, url):
    data = parse(body, url)
    gigs = [Gig(g["url"], g["gig_id"], g["title"], g["evidence"]) for g in data["gigs"]]
    limitations = [
        "Only gigsData published in this profile response; seller-wide exhaustion is not proven."
    ]
    if not complete(data):
        limitations.append("approvedGigsCount exceeds the returned gigsData length.")
    return DiscoveryResult("seller", data["url"], unique_gigs(gigs), limitations=tuple(limitations))
