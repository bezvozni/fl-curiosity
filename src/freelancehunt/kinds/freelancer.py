"""Freelancer profile: card, indicators, resume, skills with prices, tags, languages, portfolio.

Reviews come from the reviews endpoint (kinds/reviews.py), portfolio works from their own
pages (kinds/work.py); the profile leads to both. Relative times ("last project 3 months
ago", "last visit ...") are not kept: they change on every read.
"""

from urllib.parse import urljoin

from bs4 import BeautifulSoup

from collector.kind import Kind
from collector.model import ParseError
from collector.storage import Seen, saving
from ..fields import (
    details,
    grades,
    integer,
    money,
    profile_card,
    reviews_profile,
    section,
    slug,
    tab_count,
    text,
    unit,
)
from ..urls import profile_url, reviews_url, work_url
from .employer import other_profile

CARD = '#summary [data-testid="freelancer-profile-widget"]'
INDICATORS = "#summary .widget .profile-widget ul"
RESPONSE_ICON = ".ri-wechat-line"
SPECIALIZATIONS = '[data-testid="specializations"] a[href]'
PORTFOLIO = "#portfolio-items article[data-snippet-id], #portfolio article[data-snippet-id]"
COLUMNS = (
    "profile_id",
    "name",
    "location",
    "availability",
    "is_verified",
    "has_plus",
    "positive_reviews",
    "negative_reviews",
    "projects",
    "average_grade",
    "rating",
    "bids_two_weeks",
    "clients",
    "responsiveness",
    "headline",
    "resume",
    "safe_projects",
    "success_rate",
    "arbitrations",
    "grade_professionalism",
    "grade_quality",
    "grade_price",
    "grade_contact",
    "grade_schedule",
    "portfolio_count",
    "reviews_count",
    "employer_login",
)


def matches(url):
    try:
        profile_url(url, "freelancer")
    except ValueError:
        return False
    return True


def skills(soup, url):
    found = []
    block = section(soup, "Навыки и умения", "Навички та вміння", "Навички і вміння")
    for group in block.select("h3") if block is not None else []:
        listing = group.find_next_sibling("ul")
        for row in listing.select("li") if listing is not None else []:
            anchor = row.find("a")
            price = text(row.find("span"))
            amount, currency = money(price)
            found.append(
                {
                    "skill_group": text(group),
                    "skill_slug": slug(urljoin(url, anchor["href"])) if anchor else None,
                    "name": text(anchor) or text(row),
                    "price_cents": amount,
                    "currency": currency,
                    "price_unit": unit(price),
                }
            )
    return found


def specializations(soup, url):
    found = []
    for anchor in soup.select(SPECIALIZATIONS):
        place = anchor.find(string=lambda value: "мест" in value or "місц" in value)
        total = place.parent.find_next_sibling("span") if place is not None else None
        price = anchor.find(string=lambda value: "за " in value)
        price_text = text(price.parent) if price is not None else None
        amount, currency = money(price_text)
        found.append(
            {
                "skill_slug": slug(urljoin(url, anchor["href"])),
                "name": text(anchor.find("h3")) or text(anchor),
                "rank": integer(place),
                "rank_of": integer(text(total)),
                "price_cents": amount,
                "currency": currency,
                "price_unit": unit(price_text),
            }
        )
    return found


def tags(soup):
    block = section(soup, "Теги")
    if block is None:
        return []
    return list(dict.fromkeys(filter(None, (text(node) for node in block.select(".badge")))))


def languages(soup):
    found = []
    block = section(soup, "Уровень владения языками", "Рівень володіння мовами")
    for row in block.select("li") if block is not None else []:
        name = text(row.find("span"))
        level = (text(row) or "")[len(name or "") :].strip()
        if name:
            found.append({"language": name.rstrip(":").strip(), "level": level or None})
    return found


def compliments(soup):
    found = []
    block = section(soup, "Комплименты", "Компліменти")
    for item in block.select(".compliment-item") if block is not None else []:
        count = integer(text(item.select_one(".badge")))
        name = text(item.select_one("figcaption span"))
        if name and count:
            found.append({"compliment": name, "count": count})
    return found


def resume(soup):
    block = section(soup, "Резюме")
    if block is None:
        return None, None
    quote = block.select_one(".ri-double-quotes-r")
    headline = text(quote.find_next_sibling("span")) if quote is not None else None
    body = block.select_one(".formatted-text")
    return headline, body.get_text("\n", strip=True) if body is not None else None


def portfolio(soup, url):
    works: list = []
    for item in soup.select(PORTFOLIO):
        work_id = integer(item.get("data-snippet-id"))
        page = None
        for anchor in item.select("a[href]"):
            try:
                page, identity = work_url(urljoin(url, anchor["href"]))
            except ValueError:
                continue
            if identity == work_id:
                break
            page = None
        if work_id and work_id not in {work["work_id"] for work in works}:
            works.append({"work_id": work_id, "url": page})
    return works


def parse(body, url):
    url, _, login = profile_url(url, "freelancer")
    soup = BeautifulSoup(body, "html.parser")
    card = soup.select_one(CARD)
    if card is None or card.select_one(".profile-details .name") is None:
        raise ParseError("freelancehunt_freelancer_profile_without_card")
    shown = card.select_one('.profile-details .name a[href*="/freelancer/"]')
    if shown is None or profile_url(urljoin(url, str(shown["href"])), "freelancer")[2] != login:
        raise ParseError("freelancehunt_freelancer_profile_identity_mismatch")
    data = {"login": login, "url": url, **profile_card(card)}
    for block in soup.select(INDICATORS):
        data.update({key: value for key, value in details(block).items() if value is not None})
        icon = block.select_one(RESPONSE_ICON)
        if icon is not None:
            data["responsiveness"] = text(icon.parent)
    for key in ("bids_two_weeks", "clients"):
        data[key] = integer(data.get(key))
    data.update(grades(soup))
    data["headline"], data["resume"] = resume(soup)
    data["profile_id"] = reviews_profile(soup, "developer")
    data["portfolio_count"] = tab_count(soup, "tab-portfolio")
    data["reviews_count"] = tab_count(soup, "tab-reviews")
    data["employer_login"] = other_profile(soup, url, "employer")
    data["skills"] = skills(soup, url)
    data["specializations"] = specializations(soup, url)
    data["tags"] = tags(soup)
    data["languages"] = languages(soup)
    data["compliments"] = compliments(soup)
    data["works"] = portfolio(soup, url)
    return data


def numbered(rows):
    return [{"position": n, **row} for n, row in enumerate(rows)]


def records(data):
    row = {column: data.get(column) for column in COLUMNS}
    lists = {
        "freelancer_skill": numbered(data["skills"]),
        "freelancer_specialization": numbered(data["specializations"]),
        "freelancer_tag": numbered({"tag": tag} for tag in data["tags"]),
        "freelancer_language": numbered(data["languages"]),
        "freelancer_compliment": numbered(data["compliments"]),
        "freelancer_work": numbered({"work_id": work["work_id"]} for work in data["works"]),
    }
    return [Seen("freelancer", data["login"], row, lists)]


save = saving(records)


def leads_to(data):
    """The first reviews page (when there are reviews) and every portfolio work page."""
    urls = []
    if data.get("profile_id") and data.get("reviews_count") != 0:
        urls.append(reviews_url("developer", data["profile_id"]))
    urls.extend(work["url"] for work in data["works"] if work["url"])
    return urls


def complete(data):
    """Reviews are reachable and every work the tab counts has its page."""
    reviews = data.get("profile_id") is not None or not data.get("reviews_count")
    works = all(work["url"] for work in data["works"])
    counted = data.get("portfolio_count") in (None, len(data["works"]))
    return reviews and works and counted


KIND = Kind(
    kind="freelancer",
    task="detail",
    matches=matches,
    parse=parse,
    save=save,
    leads_to=leads_to,
    complete=complete,
)
