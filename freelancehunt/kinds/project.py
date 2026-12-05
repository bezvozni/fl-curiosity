"""Project page: everything the collector knows about it, top to bottom.

URL check, request (fetch_project), parse raw -> dict (JSON first, HTML only for missing
fields; bids and attachments), the shot that ties them together, the SQL that saves it, what
it leads to and when a capture is complete. The KIND row at the bottom registers it.

Parsing is pure: no network, no files, no database. The observation time comes from the
fetcher (raw["fetched_at"]); a re-parse never invents a new one.
"""

import json
import re
from datetime import datetime, timezone
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from ..db.core import (
    ROOT,
    attachment_snapshot,
    content_hash,
    encode,
    journal,
    link_person,
    link_works,
    positive_id,
    save_downloads,
    transaction,
)
from ..db.receipts import SaveReceipt
from ..internals.diagnostics import observe_shot
from ..internals.files import download_files
from ..kind import Kind
from ..urls import PROFILE_URL, PROJECT_URL, project_url

# Where each field sits on the page (CSS selectors for BeautifulSoup).
# If the site changes its markup, fix the selector here first.
JSON_BLOCKS = 'script[type="application/ld+json"],script[type="application/json"],[data-vue-component][data-props]'
PROJECT_TITLE = "h1.assignment-title"
PROJECT_DESCRIPTION = ".assignment-description"
PROJECT_BUDGET = ".assignment-budget"
EMPLOYER_LINKS = '.name a[href*="/employer/"]'
BIDS_TAB = "#tab-active_bids"
BIDS_SECTION = "#active_bids"
PAGE_CHROME = "script,style,noscript,input,textarea,header,footer,nav,.adaptive-drawer"
PAGE_MAIN = "main"
BID_NOTICES = ".notice-empty"
HIDDEN_BIDS_ICON = ".ri-eye-off-line"
BID_ROWS = "article.bid[id]"
BID_AUTHOR = '.bid-header a[href*="/freelancer/"]'
BID_COMMENT = ".bid-comment"
BID_STATS = ".bid-stats-item__value"
POSITIVE_REVIEWS_ICON = ".ri-thumb-up-line"
NEGATIVE_REVIEWS_ICON = ".ri-thumb-down-line"
AUTHOR_STATS = ".stats-cell"
NON_PROJECT_ATTACHMENTS = "article.bid, #active_bids, aside"
ATTACHMENT_LINKS = "a[href]"

# Value patterns: ids, numbers and the "bids are hidden" notice.
PROJECT_MPN = re.compile(r"(?:FREELANCEHUNT-PROJECT-)?([1-9]\d*)")
DIGITS = re.compile(r"\d+")
INTEGER = re.compile(r"-?\d+")
BID_ID = re.compile(r"bid-([1-9]\d*)")
HIDDEN_NOTICE = re.compile(r"hidden|скрыт|прихов", re.I)


def text(node):
    """Visible text or None: absent nodes are not empty strings."""
    return node.get_text(" ", strip=True) if node else None


def parse_project_text(html, url, *, observed_at=None, responses=(), load=None):
    """Parse page text you already have (no raw shot file needed). Never fetches or saves."""
    return parse_project(
        {"html": html, "url": url, "fetched_at": observed_at, "responses": responses, "load": load}
    )
    """Raw shot of a project page -> project dict with bids."""


UPSERT_PROJECT = """
INSERT INTO projects(project_id,url,title,description,budget,data_json,content_hash,
                     first_seen_at,observed_at,last_seen_at)
VALUES(:project_id,:url,:title,:description,:budget,:data_json,:content_hash,
       :observed_at,:observed_at,:observed_at)
ON CONFLICT(project_id) DO UPDATE SET
    url=excluded.url, title=excluded.title, description=excluded.description,
    budget=excluded.budget, data_json=excluded.data_json, content_hash=excluded.content_hash,
    observed_at=excluded.observed_at, last_seen_at=excluded.last_seen_at
WHERE excluded.observed_at >= projects.observed_at
"""


UPSERT_BID = """
INSERT INTO bids(bid_id,project_id,freelancer_login,url,amount,budget_text,days,duration_text,
                 published_at,text,rating,has_plus,positive_reviews,negative_reviews,
                 public_text,links_json,author_statistics_json,data_json,content_hash,
                 first_seen_at,observed_at,last_seen_at)
VALUES(:bid_id,:project_id,:freelancer_login,:url,:amount,:budget_text,:days,:duration_text,
       :published_at,:text,:rating,:has_plus,:positive_reviews,:negative_reviews,
       :public_text,:links_json,:author_statistics_json,:data_json,:content_hash,
       :observed_at,:observed_at,:observed_at)
ON CONFLICT(bid_id) DO UPDATE SET
    project_id=excluded.project_id, freelancer_login=excluded.freelancer_login,
    url=excluded.url, amount=excluded.amount, budget_text=excluded.budget_text,
    days=excluded.days, duration_text=excluded.duration_text,
    published_at=excluded.published_at, text=excluded.text, rating=excluded.rating,
    has_plus=excluded.has_plus, positive_reviews=excluded.positive_reviews,
    negative_reviews=excluded.negative_reviews, public_text=excluded.public_text,
    links_json=excluded.links_json, author_statistics_json=excluded.author_statistics_json,
    data_json=excluded.data_json, content_hash=excluded.content_hash,
    observed_at=excluded.observed_at, last_seen_at=excluded.last_seen_at
WHERE excluded.observed_at >= bids.observed_at
"""


UPSERT_PROJECT_EMPLOYER = """
INSERT INTO project_employers(project_id,employer_login,first_seen_at,last_seen_at)
VALUES(?,?,?,?)
ON CONFLICT(project_id,employer_login) DO UPDATE SET
    last_seen_at=max(project_employers.last_seen_at, excluded.last_seen_at)
"""


INSERT_PROJECT_CATEGORY = """
INSERT INTO project_categories(project_id,category_id) VALUES(?,?)
ON CONFLICT(project_id,category_id) DO NOTHING
"""


def fetch_project(url, *, fetch):
    url, _ = project_url(url)
    return fetch(
        url,
        ready="h1.assignment-title",
        select_request=lambda request: urlsplit(request.url).hostname == "freelancehunt.com"
        and not urlsplit(request.url).path.startswith("/cdn-cgi/"),
    )


def parse_project(raw):
    url, _ = project_url(raw["url"])
    documents, issues = read_project_json(raw)
    product = parse_project_json(documents, url)
    missing = {
        key
        for key in ("name", "description")
        if not isinstance(product.get(key), str) or not product[key].strip()
    }
    html_data = parse_project_html(raw["html"], url, missing)
    return pack_project(raw, product, html_data, issues)


def read_project_json(raw):
    documents, issues = read_json_html(raw["html"])
    for response in raw.get("responses", []):
        address = urlsplit(response["url"])
        if address.hostname != "freelancehunt.com" or address.path.startswith("/cdn-cgi/"):
            continue
        if "json" not in response.get("content_type", ""):
            continue
        if response["status"] != 200:
            issues.append(
                {"source": address.path, "error": "http_status", "status": response["status"]}
            )
            continue
        try:
            documents.append(json.loads(response["body"]))
        except (ValueError, TypeError):
            issues.append({"source": address.path, "error": "invalid_json"})
    return documents, issues


def parse_project_json(documents, url):
    _, project_id = project_url(url)
    pending = list(documents)
    for value in pending:
        if isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, dict):
            graph = value.get("@graph")
            if isinstance(graph, (dict, list)):
                pending.append(graph)
            kinds = value.get("@type")
            if kinds != "Product" and not (isinstance(kinds, list) and "Product" in kinds):
                continue
            identities = []
            mpn = PROJECT_MPN.fullmatch(str(value.get("mpn", "")))
            if mpn:
                identities.append(int(mpn[1]))
            for key in ("url", "@id"):
                address = value.get(key)
                if isinstance(address, str) and PROJECT_URL.fullmatch(address):
                    identities.append(project_url(address)[1])
            if identities and all(identity == project_id for identity in identities):
                return value  # Родная структура Product сохраняется без переименования и удаления полей.
    return {}


def pack_project(raw, product, html_data, issues):
    url, project_id = project_url(raw["url"])

    def field(key, fallback):
        value = product.get(key)
        return (value, "json") if isinstance(value, str) and value.strip() else (fallback, "html")

    title, title_source = field("name", html_data["title"])
    description, description_source = field("description", html_data["description"])
    if not title or not description:
        raise RuntimeError("Project title or description missing in JSON and HTML")
    return {
        "project_id": project_id,
        "url": url,
        "observed_at": raw.get("fetched_at"),
        "title": title,
        "description": description,
        "budget": html_data["budget"],
        "employers": html_data["employers"],
        "bids": html_data["bids"],
        "product_json": product,  # Включая image, offers и новые поля сервера; offers не заменяет бюджет.
        "public_page_text": html_data["public_page_text"],
        "load": raw.get("load"),
        "json_issues": issues,
        "sources": {
            "title": title_source,
            "description": description_source,
            "budget": "html",
            "employers": "html",
            "bids": "html",
        },
    }


def parse_project_files(raw):
    url, project_id = project_url(raw["url"])
    documents, issues = read_project_json(raw)
    product = parse_project_json(documents, url)
    html = parse_project_files_html(raw["html"], url)
    return {
        "kind": "project_files",
        "source_url": url,
        "source_id": project_id,
        "project_id": project_id,
        "project_url": url,
        "bid_id": None,
        "title": product.get("name") or html["title"],
        "employer": html["employer"],
        "freelancer": None,
        "files": html["files"],
        "references": html["references"],
        "native_json": product,
        "observed_at": raw["fetched_at"],
        "issues": issues,
        "load": raw.get("load"),
        "access": "login_required" if html["restricted"] else "public",
        "complete": not html["restricted"]
        and not issues
        and raw.get("load", {}).get("complete", False),
        "scope": "project_attachments_exposed_on_page",
        "sources": {"files": "html"},
    }


###############################################################################
# HTML
###############################################################################


def read_json_html(html):
    soup = BeautifulSoup(html, "html.parser")
    documents, issues = [], []
    for node in soup.select(JSON_BLOCKS):
        try:
            documents.append(json.loads(node.get("data-props") or node.get_text()))
        except (ValueError, TypeError):
            issues.append(
                {"source": node.get("type") or "component-props", "error": "invalid_json"}
            )
    return documents, issues


def parse_project_html(html, url, missing):
    soup = BeautifulSoup(html, "html.parser")

    title = text(soup.select_one(PROJECT_TITLE)) if "name" in missing else None
    description = None
    if "description" in missing:
        node = next(
            (
                node
                for node in soup.select(PROJECT_DESCRIPTION)
                if node.find_parent("article", class_="bid") is None
            ),
            None,
        )
        description = text(node)
    budget = text(soup.select_one(PROJECT_BUDGET))
    employers = {}
    for link in soup.select(EMPLOYER_LINKS):
        target = urlsplit(urljoin(url, link["href"]))
        address = urlunsplit((target.scheme, target.netloc, target.path, "", ""))
        match = PROFILE_URL.fullmatch(address)
        if match and match["role"] == "employer":
            employers[address] = {"url": address, "name": text(link)}
    count = DIGITS.search(
        (text(soup.select_one(BIDS_TAB)) or "").replace("\u00a0", "").replace(" ", ""),
    )
    bids = parse_bids_html(soup.select_one(BIDS_SECTION), int(count[0]) if count else None, url)
    for node in soup.select(PAGE_CHROME):
        node.decompose()
    return {
        "title": title,
        "description": description,
        "budget": budget,
        "employers": list(employers.values()),
        "bids": bids,
        "public_page_text": text(soup.select_one(PAGE_MAIN) or soup.body or soup),
    }


def parse_bids_html(section, advertised_count, url):

    def number(node, attribute):
        value = node.get(attribute, "")
        return int(value) if INTEGER.fullmatch(value) else None

    notices, items, issues = [], [], []
    if section is not None:
        notices = [text(node) for node in section.select(BID_NOTICES)]
        notices += [
            text(icon.parent)
            for icon in section.select(HIDDEN_BIDS_ICON)
            if not icon.find_parent("article")
        ]
    hidden = any(HIDDEN_NOTICE.search(notice or "") for notice in notices)
    seen = set()
    for bid in section.select(BID_ROWS) if section is not None else []:
        identity = BID_ID.fullmatch(bid["id"])
        if identity is None:
            issues.append("invalid_bid_id")
            continue
        bid_id = int(identity[1])
        if bid_id in seen:
            continue
        seen.add(bid_id)
        author = next(
            (
                link
                for link in bid.select(BID_AUTHOR)
                if text(link) and PROFILE_URL.fullmatch(urljoin(url, link["href"]))
            ),
            None,
        )
        author_url = urljoin(url, author["href"]) if author else None
        match = PROFILE_URL.fullmatch(author_url) if author_url else None
        if not match or match["role"] != "freelancer":
            issues.append("missing_bid_author")
        comment = bid.select_one(BID_COMMENT)
        stats = bid.select(BID_STATS)
        timestamp = number(bid, "data-date")
        published_at = None
        if timestamp is not None:
            try:
                published_at = datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
            except (ValueError, OverflowError, OSError):
                issues.append("invalid_bid_timestamp")
        positive = bid.select_one(POSITIVE_REVIEWS_ICON)
        negative = bid.select_one(NEGATIVE_REVIEWS_ICON)
        items.append(
            {
                "bid_id": bid_id,
                "url": url + "#" + bid["id"],
                "author": {"name": text(author), "url": author_url},
                "amount": number(bid, "data-amount"),
                "budget_text": text(stats[0]) if stats else None,
                "days": number(bid, "data-days"),
                "duration_text": text(stats[1]) if len(stats) > 1 else None,
                "published_at": published_at,
                "text": comment.get_text("\n", strip=True) if comment else None,
                "text_html": str(comment) if comment else None,
                "rating": number(bid, "data-rating"),
                "has_plus": bid.get("data-hasplus") == "1",
                "author_statistics": [text(node) for node in bid.select(AUTHOR_STATS)],
                "positive_reviews": text(positive.parent) if positive else None,
                "negative_reviews": text(negative.parent) if negative else None,
                "public_text": text(bid),
            }
        )
    complete = (
        section is not None
        and not hidden
        and not issues
        and advertised_count is not None
        and len(items) == advertised_count
    )
    return {
        "advertised_count": advertised_count,
        "collected_count": len(items),
        "items": items,
        "hidden_notice": hidden,
        "notices": list(dict.fromkeys(notices)),
        "public_text": text(section),
        "participants": [item["author"] for item in items],
        "complete": complete,
        "issues": issues,
        "incomplete_reason": (
            None
            if complete
            else (
                "hidden_by_site"
                if hidden
                else "invalid_bid_data" if issues else "count_mismatch_or_unknown"
            )
        ),
    }


def parse_project_files_html(html, url):
    soup = BeautifulSoup(html, "html.parser")
    title = soup.select_one(PROJECT_TITLE)
    if title is None:
        raise RuntimeError("Project content missing")
    main = soup.select_one(PAGE_MAIN) or soup
    owner = main.select_one(EMPLOYER_LINKS) or soup.select_one(EMPLOYER_LINKS)
    employer = (
        {"url": urljoin(url, owner["href"]), "name": owner.get_text(" ", strip=True)}
        if owner
        else None
    )
    for node in main.select(NON_PROJECT_ATTACHMENTS):
        node.decompose()
    files = {}
    for link in main.select(ATTACHMENT_LINKS):
        target = urljoin(url, link["href"])
        if urlsplit(target).hostname != "content.freelancehunt.com":
            continue
        if not any(
            part in urlsplit(target).path
            for part in ("/project/", "/projectsnippet/", "/attachment/", "/file/")
        ):
            continue
        name = link.get("download") or unquote(urlsplit(target).path.rsplit("/", 1)[-1])
        files[target] = {"url": target, "name": name, "role": "attachment", "source": "html"}
    if files and employer is None:
        raise RuntimeError("Project employer missing for attachment directory")
    text = main.get_text(" ", strip=True).lower()
    restricted = any(
        marker in text
        for marker in (
            "перегляд додатків доступний",
            "просмотр приложений доступен",
            "attachments are available only",
            "view attachments is available",
        )
    )
    return {
        "title": title.get_text(" ", strip=True),
        "employer": employer,
        "files": list(files.values()),
        "references": [],
        "restricted": restricted,
    }


@observe_shot
def shot_project(url, *, fetch, on_raw=None):
    url, project_id = project_url(url)
    if not callable(fetch) or (on_raw is not None and not callable(on_raw)):
        raise TypeError("Expected callable browser opener and optional raw callback")
    raw = fetch_project(url, fetch=fetch)
    if on_raw is not None:
        on_raw(raw)
    if project_url(raw["url"])[1] != project_id:
        raise RuntimeError("Redirected to another project")
    project = parse_project(raw)
    files = parse_project_files(raw)
    if files["files"] and not callable(getattr(fetch, "file", None)):
        raise TypeError("fetch.file is required for project attachments")
    project["attachment"] = download_files(files, read_file=getattr(fetch, "file", None))
    return project


def project_content(project):
    """A project without its bid list: bids are journaled one by one."""
    content = {key: value for key, value in project.items() if key not in ("bids", "attachment")}
    bids = project.get("bids", {})
    content["bids"] = {
        key: value for key, value in bids.items() if key not in ("items", "participants")
    }
    content["bids"]["bid_ids"] = sorted(bid["bid_id"] for bid in bids.get("items", []))
    if project.get("attachment") is not None:
        content["attachment"] = attachment_snapshot(project["attachment"])
    return content


def save_project(projects, database, *, root=ROOT, acquisition_id=None):
    """Save project pages with their employers, bids and works in one transaction."""
    counts = {"projects": 0, "employers": 0, "freelancers": 0, "bids": 0}
    with transaction(database) as db:
        receipt = SaveReceipt(db, acquisition_id, "project", projects)
        if receipt.found:
            return receipt.result
        employers, freelancers = set(), set()
        for project in projects:
            if "category_id" in project:
                raise ValueError("Use category_ids instead of category_id")
            project_id = positive_id(project["project_id"], "project")
            observed = project["observed_at"]
            if not observed:
                raise ValueError("Project observed_at is unknown: the fetch time must be supplied")
            content = project_content(project)
            db.execute(
                UPSERT_PROJECT,
                {
                    "project_id": project_id,
                    "url": project["url"],
                    "title": project.get("title"),
                    "description": project.get("description"),
                    "budget": project.get("budget"),
                    "data_json": encode(content),
                    "content_hash": content_hash(content),
                    "observed_at": observed,
                },
            )
            journal(db, "project", project_id, content, observed)
            for category in project.get("category_ids") or []:
                db.execute(INSERT_PROJECT_CATEGORY, (project_id, positive_id(category, "category")))
            for employer in project.get("employers", project.get("customers", [])):
                name = link_person(db, "employer", employer["url"], employer.get("name"), observed)
                db.execute(UPSERT_PROJECT_EMPLOYER, (project_id, name, observed, observed))
                employers.add(name)
            for bid in project.get("bids", {}).get("items", []):
                bid_id = positive_id(bid["bid_id"], "bid")
                author = bid["author"]
                name = link_person(db, "freelancer", author["url"], author.get("name"), observed)
                freelancers.add(name)
                values = {
                    key: bid.get(key)
                    for key in (
                        "url",
                        "amount",
                        "budget_text",
                        "days",
                        "duration_text",
                        "published_at",
                        "text",
                        "rating",
                        "has_plus",
                        "positive_reviews",
                        "negative_reviews",
                        "public_text",
                    )
                }
                values.update(
                    bid_id=bid_id,
                    project_id=project_id,
                    freelancer_login=name,
                    links_json=encode(bid.get("links")),
                    author_statistics_json=encode(bid.get("author_statistics", [])),
                    data_json=encode(bid),
                    content_hash=content_hash(bid),
                    observed_at=observed,
                )
                db.execute(UPSERT_BID, values)
                journal(db, "bid", bid_id, bid, observed)
                counts["bids"] += 1
            link_works(db, project.get("showcase", []), observed, project_id=project_id)
            attachment = project.get("attachment")
            if attachment is not None:
                if attachment.get("kind") != "project_files":
                    raise ValueError("Expected project attachments")
                save_downloads(db, attachment, "project", project_id, root)
            counts["projects"] += 1
        counts["employers"], counts["freelancers"] = len(employers), len(freelancers)
        receipt.save(counts)
    return counts


def save_one_project(data, database, acquisition_id):
    return save_project([data], database, acquisition_id=acquisition_id)


def project_leads_to(data):
    urls = [person["url"] for person in data.get("employers", [])]
    urls.extend(bid["author"]["url"] for bid in data["bids"]["items"])
    urls.extend(item["source_url"] for item in data.get("showcase", []) if item.get("source_url"))
    return urls


def project_complete(data):
    return all(
        (data.get(key) or {}).get("complete") is True for key in ("load", "bids", "attachment")
    )


KIND = Kind(
    kind="project",
    path="project",
    refresh="project",
    shot=shot_project,
    parse=parse_project,
    save=save_one_project,
    leads_to=project_leads_to,
    complete=project_complete,
)
