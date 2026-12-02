import re
import json
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit, urlunsplit, unquote
from bs4 import BeautifulSoup
from .shot_spec.download_files import download_files
from .diagnostics import observe_shot

PROJECT_URL = re.compile(
    r"(?P<url>https://freelancehunt\.com/(?:ua/|en/|ru/)?project/[^/?#\s]+/(?P<id>[1-9]\d*)\.html)(?:[?#][^\s]*)?"
)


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


def project_url(url):
    match = PROJECT_URL.fullmatch(url) if isinstance(url, str) else None
    if match is None:
        raise ValueError("Expected an HTTPS Freelancehunt project URL")
    return match["url"], int(match["id"])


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


def fetch_project(url, *, fetch):
    url, _ = project_url(url)
    return fetch(
        url,
        ready="h1.assignment-title",
        select_request=lambda request: urlsplit(request.url).hostname == "freelancehunt.com"
        and not urlsplit(request.url).path.startswith("/cdn-cgi/"),
    )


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
            mpn = re.fullmatch(r"(?:FREELANCEHUNT-PROJECT-)?([1-9]\d*)", str(value.get("mpn", "")))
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
        "observed_at": raw.get("fetched_at") or datetime.now(timezone.utc).isoformat(),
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
    for node in soup.select(
        'script[type="application/ld+json"],script[type="application/json"],[data-vue-component][data-props]'
    ):
        try:
            documents.append(json.loads(node.get("data-props") or node.get_text()))
        except (ValueError, TypeError):
            issues.append(
                {"source": node.get("type") or "component-props", "error": "invalid_json"}
            )
    return documents, issues


def parse_project_html(html, url, missing):
    profile_url = re.compile(
        r"https://freelancehunt\.com/(?:ua/|en/|ru/)?(?P<role>employer|freelancer)/[^/?#\s]+\.html"
    )
    soup = BeautifulSoup(html, "html.parser")

    def text(node):
        return node.get_text(" ", strip=True) if node else None

    title = text(soup.select_one("h1.assignment-title")) if "name" in missing else None
    description = None
    if "description" in missing:
        node = next(
            (
                node
                for node in soup.select(".assignment-description")
                if node.find_parent("article", class_="bid") is None
            ),
            None,
        )
        description = text(node)
    budget = text(soup.select_one(".assignment-budget"))
    employers = {}
    for link in soup.select('.name a[href*="/employer/"]'):
        target = urlsplit(urljoin(url, link["href"]))
        address = urlunsplit((target.scheme, target.netloc, target.path, "", ""))
        match = profile_url.fullmatch(address)
        if match and match["role"] == "employer":
            employers[address] = {"url": address, "name": text(link)}
    count = re.search(
        r"\d+",
        (text(soup.select_one("#tab-active_bids")) or "").replace("\u00a0", "").replace(" ", ""),
    )
    bids = parse_bids_html(soup.select_one("#active_bids"), int(count[0]) if count else None, url)
    for node in soup.select(
        "script,style,noscript,input,textarea,header,footer,nav,.adaptive-drawer"
    ):
        node.decompose()
    return {
        "title": title,
        "description": description,
        "budget": budget,
        "employers": list(employers.values()),
        "bids": bids,
        "public_page_text": text(soup.select_one("main") or soup.body or soup),
    }


def parse_bids_html(section, advertised_count, url):
    profile_url = re.compile(
        r"https://freelancehunt\.com/(?:ua/|en/|ru/)?(?P<role>employer|freelancer)/[^/?#\s]+\.html"
    )

    def text(node):
        return node.get_text(" ", strip=True) if node else None

    def number(node, attribute):
        value = node.get(attribute, "")
        return int(value) if re.fullmatch(r"-?\d+", value) else None

    notices, items, issues = [], [], []
    if section is not None:
        notices = [text(node) for node in section.select(".notice-empty")]
        notices += [
            text(icon.parent)
            for icon in section.select(".ri-eye-off-line")
            if not icon.find_parent("article")
        ]
    hidden = any(re.search(r"hidden|скрыт|прихов", notice or "", re.I) for notice in notices)
    seen = set()
    for bid in section.select("article.bid[id]") if section is not None else []:
        identity = re.fullmatch(r"bid-([1-9]\d*)", bid["id"])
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
                for link in bid.select('.bid-header a[href*="/freelancer/"]')
                if text(link) and profile_url.fullmatch(urljoin(url, link["href"]))
            ),
            None,
        )
        author_url = urljoin(url, author["href"]) if author else None
        match = profile_url.fullmatch(author_url) if author_url else None
        if not match or match["role"] != "freelancer":
            issues.append("missing_bid_author")
        comment = bid.select_one(".bid-comment")
        stats = bid.select(".bid-stats-item__value")
        timestamp = number(bid, "data-date")
        published_at = None
        if timestamp is not None:
            try:
                published_at = datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
            except (ValueError, OverflowError, OSError):
                issues.append("invalid_bid_timestamp")
        positive = bid.select_one(".ri-thumb-up-line")
        negative = bid.select_one(".ri-thumb-down-line")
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
                "author_statistics": [text(node) for node in bid.select(".stats-cell")],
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
    title = soup.select_one("h1.assignment-title")
    if title is None:
        raise RuntimeError("Project content missing")
    main = soup.select_one("main") or soup
    owner = main.select_one('.name a[href*="/employer/"]') or soup.select_one(
        '.name a[href*="/employer/"]'
    )
    employer = (
        {"url": urljoin(url, owner["href"]), "name": owner.get_text(" ", strip=True)}
        if owner
        else None
    )
    for node in main.select("article.bid, #active_bids, aside"):
        node.decompose()
    files = {}
    for link in main.select("a[href]"):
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
