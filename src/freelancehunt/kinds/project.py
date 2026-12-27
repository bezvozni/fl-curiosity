"""Project page: what the page adds to the feed's project - bids, attachments, views, status.

The project's own facts (title, budget, skills, dates) come from the API feed (kinds/feed.py);
this page gives project_page (its counters and status), every shown bid with its freelancer,
and the project's attachments, which go to the media workers. The site hides some bids from
guests (hidden by the employer, Plus freelancers); bids_count counts them, bids_shown does not.
"""

import json
import re
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

from collector.kind import Kind
from collector.model import ParseError
from collector.storage import Seen, saving
from ..fields import from_unix, integer, money, text
from ..urls import PROFILE_URL, profile_url, project_url

# Where each fact sits on the page; if the site changes its markup, fix the selector here.
TITLE = "h1.assignment-title"
CATEGORIES = ".assignment-categories a"
BUDGET = ".assignment-budget"
STATUS = "status-widget[steps-json]"
BIDS_TAB = "#tab-active_bids"
BIDS = "#active_bids"
BID_ROWS = "article.bid[id]"
BID_NOTICES = ".notice-empty"
HIDDEN_ICON = ".ri-eye-off-line"
BID_AUTHOR = 'a[href*="/freelancer/"]'
BID_STATS = ".bid-stats-item__value"
BID_COMMENT = ".bid-comment"
BID_WORKS = "[data-snippet-id]"
EMPLOYER = 'aside .profile-details .name a[href*="/employer/"]'
VIEWS_ICON = "aside .ri-eye-line"
NOT_ATTACHMENTS = "article.bid, #active_bids, aside"
ATTACHMENT_PATHS = ("/project/", "/projectsnippet/", "/attachment/", "/file/")
BID_ID = re.compile(r"bid-([1-9]\d*)")
HIDDEN = re.compile(r"hidden|скрыт|прихов", re.I)


def matches(url):
    try:
        project_url(url)
    except ValueError:
        return False
    return True


def status(soup):
    """The status the page's progress widget marks current (the first step not completed)."""
    node = soup.select_one(STATUS)
    try:
        steps = json.loads(node["steps-json"]) if node is not None else []
    except (ValueError, TypeError):
        return None
    current = [step for step in steps if isinstance(step, dict) and not step.get("isCompleted")]
    chosen = current[0] if current else (steps[-1] if steps else None)
    return chosen.get("activeStatus") if isinstance(chosen, dict) else None


def bid(node, url, project_id):
    identity = BID_ID.fullmatch(node["id"])
    if identity is None:
        return None
    author = None
    for candidate in node.select(BID_AUTHOR):
        try:
            _, role, login = profile_url(urljoin(url, candidate["href"]))
        except ValueError:
            continue
        if role == "freelancer":
            author = login
            break
    stats = node.select(BID_STATS)
    amount, currency = money(text(stats[0])) if stats else (None, None)
    if amount is None and integer(node.get("data-amount")) is not None:
        amount = integer(node["data-amount"]) * 100
    comment = node.select_one(BID_COMMENT)
    works = []
    for item in node.select(BID_WORKS):
        work_id = integer(item.get("data-snippet-id"))
        if work_id and work_id not in works:
            works.append(work_id)
    return {
        "bid_id": int(identity[1]),
        "project_id": project_id,
        "freelancer_login": author,
        "amount_cents": amount,
        "currency": currency,
        "days": integer(node.get("data-days")),
        "published_at": from_unix(node.get("data-date")),
        "comment": comment.get_text("\n", strip=True) if comment else None,
        "works": works,
    }


def attachments(soup, url):
    """Files the project itself shows (not the bids' or the sidebar's)."""
    main = soup.select_one("main") or soup
    for node in main.select(NOT_ATTACHMENTS):
        node.decompose()
    found: dict = {}
    for anchor in main.select("a[href]"):
        target = urljoin(url, anchor["href"])
        parts = urlsplit(target)
        if parts.hostname != "content.freelancehunt.com":
            continue
        if not any(part in parts.path for part in ATTACHMENT_PATHS):
            continue
        name = anchor.get("download") or unquote(parts.path.rsplit("/", 1)[-1])
        found.setdefault(target, name)
    return [{"url": target, "name": name} for target, name in found.items()]


def parse(body, url):
    url, project_id = project_url(url)
    soup = BeautifulSoup(body, "html.parser")
    title = text(soup.select_one(TITLE))
    if title is None:
        raise ParseError("freelancehunt_project_page_without_title")
    section = soup.select_one(BIDS)
    notices = [text(node) for node in section.select(BID_NOTICES)] if section else []
    if section is not None:
        notices += [
            text(icon.parent)
            for icon in section.select(HIDDEN_ICON)
            if not icon.find_parent("article")
        ]
    bids: list = []
    for node in section.select(BID_ROWS) if section is not None else []:
        found = bid(node, url, project_id)
        if found is not None and found["bid_id"] not in {item["bid_id"] for item in bids}:
            bids.append(found)
    employer = soup.select_one(EMPLOYER)
    employer_login = None
    if employer is not None:
        try:
            employer_login = profile_url(urljoin(url, str(employer["href"])), "employer")[2]
        except ValueError:
            pass
    views = soup.select_one(VIEWS_ICON)
    budget = money(text(soup.select_one(BUDGET)))
    tab = soup.select_one(BIDS_TAB)
    return {
        "project_id": project_id,
        "url": url,
        "title": title,
        "budget_cents": budget[0],
        "currency": budget[1],
        "category": " / ".join(filter(None, (text(a) for a in soup.select(CATEGORIES)))) or None,
        "status_id": status(soup),
        "views": integer(text(views.parent)) if views is not None else None,
        "bids_count": integer(text(tab.select_one(".badge") or tab)) if tab is not None else None,
        "bids_hidden_notice": int(any(HIDDEN.search(notice or "") for notice in notices)),
        "employer_login": employer_login,
        "bids": bids,
        "attachments": attachments(soup, url),
    }


def records(data):
    row = {
        key: data[key]
        for key in (
            "title",
            "budget_cents",
            "currency",
            "category",
            "status_id",
            "views",
            "bids_count",
            "bids_hidden_notice",
            "employer_login",
        )
    }
    row["bids_shown"] = len(data["bids"])
    lists = {
        "project_attachment": [
            {"position": n, **item} for n, item in enumerate(data["attachments"])
        ]
    }
    items = [Seen("project_page", data["project_id"], row, lists)]
    for item in data["bids"]:
        values = {key: value for key, value in item.items() if key not in ("bid_id", "works")}
        works = [{"position": n, "work_id": work} for n, work in enumerate(item["works"])]
        items.append(Seen("bid", item["bid_id"], values, {"bid_work": works}))
    return items


save = saving(records)


def leads_to(data):
    """The employer's and every bidder's profile."""
    logins = [("employer", data["employer_login"])]
    logins += [("freelancer", item["freelancer_login"]) for item in data["bids"]]
    return [
        f"https://freelancehunt.com/{role}/{login}.html"
        for role, login in dict.fromkeys(logins)
        if login and PROFILE_URL.fullmatch(f"https://freelancehunt.com/{role}/{login}.html")
    ]


def media(data):
    return [item["url"] for item in data["attachments"]]


def complete(data):
    """Every bid the tab counts is shown and every bid has its freelancer."""
    return data["bids_count"] == len(data["bids"]) and all(
        item["freelancer_login"] for item in data["bids"]
    )


KIND = Kind(
    kind="project",
    task="detail",
    matches=matches,
    parse=parse,
    save=save,
    leads_to=leads_to,
    complete=complete,
)
