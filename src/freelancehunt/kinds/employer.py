"""Employer profile: the card, the indicators and the average grades freelancers gave.

The reviews themselves come from the reviews endpoint (kinds/reviews.py): the profile leads to
its first page. Relative times ("last visit 5 days ago") are not kept.
"""

from urllib.parse import urljoin

from bs4 import BeautifulSoup

from collector.kind import Kind
from collector.model import ParseError
from collector.storage import Seen, saving
from ..fields import details, grades, integer, profile_card, reviews_profile, tab_count, text
from ..urls import profile_url, reviews_url

CARD = "#summary .profile-widget"
INDICATORS = "#summary .widget .profile-widget ul"
COMPANY = '.profile-details a[href*="/company/"]'
COLUMNS = (
    "profile_id",
    "name",
    "location",
    "company",
    "company_url",
    "is_verified",
    "has_plus",
    "projects",
    "average_grade",
    "rating",
    "projects_completed",
    "freelancers_hired",
    "member_for",
    "safe_projects",
    "arbitrations",
    "grade_payment",
    "grade_task",
    "grade_requirements",
    "grade_contact",
    "reviews_count",
    "freelancer_login",
)


def matches(url):
    try:
        profile_url(url, "employer")
    except ValueError:
        return False
    return True


def other_profile(soup, url, role):
    """The login of the same person's profile in the other role, when the page links it."""
    for anchor in soup.select(f'#summary a[href*="/{role}/"]'):
        try:
            return profile_url(urljoin(url, anchor["href"]), role)[2]
        except ValueError:
            continue
    return None


def parse(body, url):
    url, _, login = profile_url(url, "employer")
    soup = BeautifulSoup(body, "html.parser")
    card = soup.select_one(CARD)
    if card is None or card.select_one(".profile-details .name") is None:
        raise ParseError("freelancehunt_employer_profile_without_card")
    shown = card.select_one('.profile-details .name a[href*="/employer/"]')
    if shown is None or profile_url(urljoin(url, str(shown["href"])), "employer")[2] != login:
        raise ParseError("freelancehunt_employer_profile_identity_mismatch")
    data = {"login": login, "url": url, **profile_card(card)}
    for block in soup.select(INDICATORS):
        data.update({key: value for key, value in details(block).items() if value is not None})
    for key in ("projects_completed", "freelancers_hired"):
        data[key] = integer(data.get(key))
    company = card.select_one(COMPANY)
    data["company"] = text(company)
    data["company_url"] = urljoin(url, str(company["href"])) if company is not None else None
    data.update(grades(soup))
    data["profile_id"] = reviews_profile(soup, "employer")
    data["reviews_count"] = tab_count(soup, "tab-reviews")
    data["freelancer_login"] = other_profile(soup, url, "freelancer")
    return data


def records(data):
    row = {column: data.get(column) for column in COLUMNS}
    return [Seen("employer", data["login"], row)]


save = saving(records)


def leads_to(data):
    """The first page of the employer's reviews, when there are any."""
    if data.get("profile_id") and data.get("reviews_count") != 0:
        return [reviews_url("employer", data["profile_id"])]
    return []


def complete(data):
    return data.get("profile_id") is not None or not data.get("reviews_count")


KIND = Kind(
    kind="employer",
    task="detail",
    matches=matches,
    parse=parse,
    save=save,
    leads_to=leads_to,
    complete=complete,
)
