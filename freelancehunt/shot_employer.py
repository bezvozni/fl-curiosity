import re
import json
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit, urljoin, parse_qs
from bs4 import BeautifulSoup

from .empty_reviews import apply_inferred
from .shot_spec.employer import prepare_employer
from .diagnostics import observe_shot

EMPLOYER_URL = re.compile(
    r"(?P<url>https://freelancehunt\.com/(?:ua/|en/|ru/)?employer/(?P<name>[^/?#\s]+)\.html)(?:[?#][^\s]*)?"
)


@observe_shot
def shot_employer(url, *, fetch, on_raw=None):
    url, username = employer_url(url)
    if not callable(fetch) or on_raw is not None and not callable(on_raw):
        raise TypeError("Expected callable browser and optional raw callback")
    raw = fetch_employer(url, fetch=fetch)
    if on_raw is not None:
        on_raw(raw)
    if employer_url(raw["url"])[1] != username:
        raise RuntimeError("Redirected to another employer")
    return parse_employer(raw)


def employer_url(url):
    match = EMPLOYER_URL.fullmatch(url) if isinstance(url, str) else None
    if match is None:
        raise ValueError("Expected an HTTPS Freelancehunt employer URL")
    return match["url"], match["name"]


def parse_employer(raw):
    documents, issues = read_employer_json(raw)  # JSON: сначала данные самого сайта.
    data = parse_employer_json(documents, raw["url"])
    data["json_issues"] = issues
    html = parse_employer_html(
        raw["html"], raw["url"], missing={"name"} - data.keys()
    )  # HTML: только недостающие поля.
    return pack_employer(raw, data, html)


def fetch_employer(url, *, fetch):
    def relevant(request):
        target = urlsplit(request.url)
        return target.hostname == "freelancehunt.com" and not target.path.startswith("/cdn-cgi/")

    return fetch(
        url, ready=".profile-details .name", select_request=relevant, prepare=prepare_employer
    )


def review_page(url, profile_id):
    endpoint = urlsplit(url)
    if endpoint.scheme != "https" or endpoint.netloc != "freelancehunt.com":
        return None
    if not re.fullmatch(
        r"/(?:ua/|en/|ru/)?profile/dofetchreviews/about/employer/profile/" + str(profile_id),
        endpoint.path,
    ):
        return None
    values = parse_qs(endpoint.query).get("page", ["1"])
    return int(values[0]) if len(values) == 1 and re.fullmatch(r"[1-9]\d*", values[0]) else None


def valid_reviews(value):
    return (
        isinstance(value, dict)
        and value.get("ok") is True
        and type(value.get("totalItemCount")) is int
        and value["totalItemCount"] >= 0
        and type(value.get("pageCount")) is int
        and value["pageCount"] >= 0
        and isinstance(value.get("items"), list)
        and (value["totalItemCount"] == 0 or value["pageCount"] > 0)
    )


def read_employer_json(raw):
    documents, issues = read_json_html(raw["html"])
    for response in raw.get("responses", []):
        endpoint = urlsplit(response.get("url", ""))
        if (
            endpoint.netloc != "freelancehunt.com"
            or "/dofetchreviews/about/employer/profile/" not in endpoint.path
        ):
            continue
        try:
            value = json.loads(response["body"])
        except (ValueError, TypeError, KeyError):
            value = None
            issues.append(
                {"source": "reviews", "error": "invalid_json", "status": response.get("status")}
            )
        documents.append(
            {
                "kind": "network",
                "url": response["url"],
                "status": response.get("status"),
                "data": value,
            }
        )
    return documents, issues


def parse_employer_json(documents, url):
    _, username = employer_url(url)
    result = {"profile_json": {}, "reviews_config": {}, "review_pages": []}

    def persons(value):
        if isinstance(value, list):
            for item in value:
                yield from persons(item)
        elif isinstance(value, dict):
            types = value.get("@type", [])
            if types == "Person" or isinstance(types, list) and "Person" in types:
                yield value
            yield from persons(value.get("@graph", []))

    for document in documents:
        value = document["data"]
        if document.get("kind") == "ld":
            for person in persons(value):
                if (
                    isinstance(person.get("url"), str)
                    and EMPLOYER_URL.fullmatch(person["url"])
                    and employer_url(person["url"])[1] == username
                ):
                    result["profile_json"] = person
                    if isinstance(person.get("name"), str) and person["name"].strip():
                        result["name"] = person["name"]
        if (
            document.get("component") == "ReviewsApp"
            and isinstance(value, dict)
            and value.get("profileType") == "employer"
        ):
            if type(value.get("profileId")) is int and value["profileId"] > 0:
                result["profile_id"] = value["profileId"]
                result["reviews_config"] = value
    items, pages, issues = {}, {}, []
    total, count = None, None
    for document in documents:
        number = review_page(document.get("url", ""), result.get("profile_id"))
        if number is None:
            continue
        value = document["data"]
        if document.get("status") != 200 or not valid_reviews(value):
            issues.append({"invalid_review_page": number, "status": document.get("status")})
            continue
        result["review_pages"].append(
            {"page": number, "data": value}
        )  # Исходник: сохраняем все родные поля ответа.
        if total is not None and (total, count) != (value["totalItemCount"], value["pageCount"]):
            issues.append("reviews_changed_during_collection")
        total, count = value["totalItemCount"], value["pageCount"]
        if number in pages and pages[number] != value:
            issues.append({"review_page_changed": number})
        pages[number] = value
        for item in value["items"]:
            if (
                not isinstance(item, dict)
                or type(item.get("reviewId")) is not int
                or item["reviewId"] <= 0
            ):
                issues.append("invalid_review_item")
                continue
            employer = item.get("employer")
            if not isinstance(employer, dict) or employer.get("id") != result.get("profile_id"):
                issues.append("review_employer_mismatch")
                continue
            key = item["reviewId"]
            if key in items and items[key] != item:
                issues.append({"review_changed": key})
            items[key] = item
    if total is None:
        issues.append("reviews_unavailable")
    required = set(range(1, max(1, count or 0) + 1))
    result["reviews"] = {
        "items": list(items.values()),
        "advertised_count": total,
        "collected_count": len(items),
        "source": "json" if total is not None else "unavailable",
        "complete": total is not None
        and not issues
        and len(items) == total
        and required <= pages.keys(),
        "issues": issues,
    }
    return result


def pack_employer(raw, data, html):
    result = {**html, **{k: v for k, v in data.items() if k != "reviews"}}
    result["reviews"] = {**html["reviews"], **data["reviews"]}
    apply_inferred(result, raw)
    if not result.get("name"):
        raise RuntimeError("Employer name missing in JSON and HTML")
    result["observed_at"] = raw.get("fetched_at") or datetime.now(timezone.utc).isoformat()
    result["load"] = raw.get("load")
    result["sources"] = {
        "name": "json" if "name" in data else "html",
        "profile_id": "json" if "profile_id" in data else "missing",
        "reviews": result["reviews"]["source"],
        "location": "html",
        "statistics": "html",
        "sections": "html",
        "projects": "html",
    }
    return result


###############################################################################
# HTML
###############################################################################


def read_json_html(html):
    documents, issues = [], []
    soup = BeautifulSoup(html, "html.parser")
    for node in soup.select(
        'script[type="application/ld+json"],[data-vue-component="ReviewsApp"][data-props]'
    ):
        try:
            value = json.loads(node.get("data-props") or node.get_text())
        except (ValueError, TypeError):
            issues.append(
                {"source": node.get("data-vue-component") or "ld", "error": "invalid_json"}
            )
            continue
        documents.append(
            {
                "kind": "props" if node.has_attr("data-props") else "ld",
                "component": node.get("data-vue-component"),
                "data": value,
            }
        )
    return documents, issues


def parse_employer_html(html, url, missing=None):
    url, username = employer_url(url)
    missing = set(missing) if missing is not None else {"name"}
    soup = BeautifulSoup(html, "html.parser")
    body = soup.select_one("main")
    details = body.select_one(".profile-details") if body else None

    def text(node):
        return " ".join(node.get_text(" ", strip=True).split()) if node else None

    name = text(details.select_one(".name")) if details and "name" in missing else None
    if not details:
        raise RuntimeError("Profile content not verified")
    identity = details.select_one(".name a[href]")
    if not identity or employer_url(urljoin(url, identity["href"]))[1] != username:
        raise RuntimeError("Profile identity mismatch")

    def links(node, pattern=None):
        result = {}
        for a in node.select("a[href]") if node else []:
            target = urljoin(url, a["href"])
            if urlsplit(target).scheme not in ("https", "http") or (
                pattern
                and (
                    urlsplit(target).netloc != "freelancehunt.com"
                    or not re.search(pattern, urlsplit(target).path)
                )
            ):
                continue
            label = text(a)
            if target not in result or label:
                result[target] = {"url": target, "text": label}
        return list(result.values())

    location = details.select_one(".ri-map-pin-line")
    statistics = list(dict.fromkeys(text(n) for n in body.select(".stats-cell")))
    sections = []
    for heading in body.select("h2.widget-title"):
        container = heading.find_parent("section") or heading.parent
        value = {"title": text(heading), "text": text(container)}
        if value not in sections:
            sections.append(value)
    reviews = body.select_one("#reviews")

    def advertised(selector):
        node = body.select_one(selector)
        match = re.search(r"\d+", text(node) or "")
        return int(match[0]) if match else None

    result = {
        "profile_id": None,
        "username": username,
        "role": "employer",
        "url": url,
        "observed_at": None,
        "language": soup.html.get("lang") if soup.html else None,
        "name": name,
        "location": text(location.parent) if location else None,
        "statistics": statistics,
        "sections": sections,
        "projects": links(body, r"/project/[^/]+/\d+\.html$"),
        "reviews": {
            "items": [],
            "public_text": text(reviews),
            "links": links(reviews),
            "advertised_count": advertised("#tab-reviews"),
            "collected_count": 0,
            "complete": False,
            "source": "html",
            "scope": "observed_review_pages",
        },
    }
    for element in body.select("script,style,noscript,input,textarea,nav,header,footer"):
        element.decompose()
    result["public_page_text"] = text(body)
    return result
