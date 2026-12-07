"""Small readers every Freelancehunt page shares: text, numbers, money, labels, profile cards.

Freelancehunt answers in Russian or Ukrainian (a /ua/ page); the labels the parsers look for
are listed in both. Pure functions: no network, no database.
"""

from datetime import datetime, timezone
import json
import re
from urllib.parse import urljoin, urlsplit

INTEGER = re.compile(r"-?\d+")
DECIMAL = re.compile(r"\d+(?:[.,]\d+)?")
MONEY = re.compile(r"(\d[\d\s  ]*(?:[.,]\d+)?)\s*([A-Z]{3}|грн|₴|\$|€)")
CURRENCIES = {"грн": "UAH", "₴": "UAH", "$": "USD", "€": "EUR"}
SLUG = re.compile(r"/freelancers/(?:[^/?#]+/)*([^/?#]+)/?$")

# One label in Russian and Ukrainian -> one column name.
LABELS = {
    "Проектов": "projects",
    "Проєктів": "projects",
    "Проекты": "projects",
    "Проєкти": "projects",
    "Оценка": "average_grade",
    "Оцінка": "average_grade",
    "Рейтинг": "rating",
    "Проектов завершено": "projects_completed",
    "Проєктів завершено": "projects_completed",
    "Сотрудничество с фрилансерами": "freelancers_hired",
    "Співпраця з фрилансерами": "freelancers_hired",
    "Сотрудничество с заказчиками": "clients",
    "Співпраця із замовниками": "clients",
    "Співпраця з замовниками": "clients",
    "На сервисе": "member_for",
    "На сервісі": "member_for",
    "Ставки за последние две недели": "bids_two_weeks",
    "Ставки за останні два тижні": "bids_two_weeks",
    "Всего проектов": "safe_projects",
    "Всього проєктів": "safe_projects",
    "Средняя оценка": "average_grade",
    "Середня оцінка": "average_grade",
    "Оплата": "grade_payment",
    "Постановка задачи": "grade_task",
    "Постановка завдання": "grade_task",
    "Четкость требований": "grade_requirements",
    "Чіткість вимог": "grade_requirements",
    "Контактность": "grade_contact",
    "Контактність": "grade_contact",
    "Профессионализм": "grade_professionalism",
    "Професіоналізм": "grade_professionalism",
    "Качество": "grade_quality",
    "Якість": "grade_quality",
    "Цена": "grade_price",
    "Ціна": "grade_price",
    "Сроки": "grade_schedule",
    "Терміни": "grade_schedule",
}
PER_HOUR = ("за час", "за годину")
PER_PROJECT = ("за проект", "за проєкт")


def text(node):
    """The visible text of a node on one line, or None."""
    if node is None:
        return None
    value = " ".join(node.get_text(" ", strip=True).split())
    return value or None


def integer(value):
    """'1 247' -> 1247; '-' or nothing -> None."""
    if value is None:
        return None
    match = INTEGER.search(str(value).replace(" ", "").replace(" ", "").replace(" ", ""))
    return int(match[0]) if match else None


def decimal(value):
    """'4.9' or '4,9' -> 4.9; '-' -> None."""
    match = DECIMAL.search(str(value or ""))
    return float(match[0].replace(",", ".")) if match else None


def money(value):
    """'47 500 UAH' -> (4750000, 'UAH'); no amount -> (None, None)."""
    match = MONEY.search(str(value or ""))
    if match is None:
        return None, None
    amount = match[1].replace(" ", "").replace(" ", "").replace(" ", "")
    return round(float(amount.replace(",", ".")) * 100), CURRENCIES.get(match[2], match[2])


def unit(value):
    """'500 UAH за час' -> 'hour'; 'за проект' -> 'project'."""
    lowered = str(value or "").lower()
    if any(word in lowered for word in PER_HOUR):
        return "hour"
    if any(word in lowered for word in PER_PROJECT):
        return "project"
    return None


def cents(amount):
    return round(amount * 100) if isinstance(amount, (int, float)) else None


def flag(value):
    return None if value is None else int(bool(value))


def utc(value):
    """An ISO time with an offset ('2026-10-08T15:58:37+03:00') in UTC; else None."""
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return moment.astimezone(timezone.utc).isoformat()


def from_unix(value):
    try:
        return datetime.fromtimestamp(int(value), timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def label(value):
    """'Проектов завершено:' -> 'projects_completed'; unknown labels -> None."""
    return LABELS.get(str(value or "").strip().rstrip(":").strip())


def slug(url):
    """The last part of a /freelancers/<group>/<skill> link."""
    match = SLUG.search(urlsplit(url or "").path)
    return match[1] if match else None


def link(base, node):
    """The absolute URL of a link node, or None."""
    if node is None or not node.get("href"):
        return None
    return urljoin(base, node["href"])


def stats_cells(container):
    """The Projects / Grade / Rating cells of a profile card."""
    found = {}
    for cell in container.select(".stats-cell") if container is not None else []:
        spans = cell.find_all("span", recursive=False)
        name = label(text(spans[0])) if spans else None
        value = text(cell.select_one(".stats-value"))
        if name and name not in found:
            found[name] = decimal(value) if name == "average_grade" else integer(value)
    return found


def details(container):
    """'<span>Label:</span> value' rows of an indicators list -> {column: text}."""
    found = {}
    for row in container.select("li") if container is not None else []:
        if "stats-cell" in (row.get("class") or []):
            continue
        caption = row.find("span")
        name = label(text(caption))
        if not name:
            continue
        value = text(row)
        found[name] = value[len(text(caption)) :].strip() if value else None
    return found


def grades(soup):
    """The average-grade block of a profile: total projects, arbitrations, grades by criterion."""
    found = {}
    total = soup.find("span", string=lambda value: label(value) == "safe_projects")
    section = total.find_parent("section") if total is not None else None
    if section is None:
        return found
    for node in section.find_all("span"):
        name = label(text(node))
        if name is None:
            continue
        if name.startswith("grade_"):
            value = node.find_previous_sibling("span")
            found[name] = decimal(text(value))
        elif name == "safe_projects":
            found[name] = integer(text(node.find_next_sibling("span")))
        elif name == "average_grade":
            holder = node.find_next_sibling()
            found[name] = decimal(text(holder.find("span") if holder else None))
    for badge in section.select(".badge"):
        value = text(badge) or ""
        lowered = value.lower()
        if "арбитраж" in lowered or "арбітраж" in lowered:
            found["arbitrations"] = integer(value)
        elif "%" in value:
            found["success_rate"] = integer(value)
    return found


def profile_card(widget):
    """The profile widget of a profile page: name, location, badges, thumbs and stats."""
    card = {}
    if widget is None:
        return card
    profile = widget.select_one(".profile-details")
    card["name"] = text(profile.select_one(".name")) if profile else None
    pin = profile.select_one(".ri-map-pin-line") if profile else None
    card["location"] = text(pin.parent) if pin is not None else None
    card["is_verified"] = int(widget.select_one(".verified__badge") is not None)
    card["has_plus"] = int(widget.select_one('img[alt="Plus"], img[src*="plus.svg"]') is not None)
    for icon, column in (
        (".ri-thumb-up-line", "positive_reviews"),
        (".ri-thumb-down-line", "negative_reviews"),
    ):
        node = profile.select_one(icon) if profile else None
        if node is not None:
            card[column] = integer(text(node.parent))
    badge = profile.select_one(".badge") if profile else None
    card["availability"] = text(badge)
    card.update(stats_cells(widget))
    return card


def section(soup, *titles):
    """The widget section whose title is one of titles (both languages)."""
    for heading in soup.select("h2.widget-title"):
        if text(heading) in titles:
            return heading.find_parent("section") or heading.parent
    return None


def tab_count(soup, tab_id):
    """The counter of a page tab ('Отзывы 19' -> 19); None without the tab."""
    tab = soup.select_one("#" + tab_id)
    if tab is None:
        return None
    return integer(text(tab.select_one(".badge") or tab))


def reviews_profile(soup, role):
    """The profile id the page's reviews component asks the reviews endpoint for."""
    for node in soup.select('[data-vue-component="ReviewsApp"][data-props]'):
        try:
            props = json.loads(node["data-props"])
        except (ValueError, TypeError):
            continue
        if isinstance(props, dict) and props.get("profileType") == role:
            identity = props.get("profileId")
            if isinstance(identity, int) and identity > 0:
                return identity
    return None
