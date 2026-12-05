"""Freelancer profile with reviews and portfolio links: request, parse, shot, save, registration."""

import json
import re
import time
from datetime import datetime, timezone
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup

from ..db.core import link_works, save_person, transaction
from ..db.receipts import SaveReceipt
from ..internals.diagnostics import observe_shot
from ..kind import Kind
from ..reviews import apply_inferred, profile_complete, read_json_html, valid_reviews
from ..urls import FREELANCER_URL, freelancer_url


def fetch_freelancer(url, *, fetch):
    def relevant(request):
        target = urlsplit(request.url)
        return target.hostname == "freelancehunt.com" and not target.path.startswith("/cdn-cgi/")

    return fetch(
        url, ready=".profile-details .name", select_request=relevant, prepare=prepare_freelancer
    )


def prepare_freelancer(page, responses, issues, settle, deadline):
    tab = page.locator("#tab-reviews")
    if tab.count() and tab.first.is_visible():
        try:
            tab.first.click(timeout=max(1, min(5000, int((deadline - time.monotonic()) * 1000))))
            settle()
        except Exception as error:
            issues.append({"reviews_tab": type(error).__name__})
    portfolio = page.locator("#tab-portfolio")
    if portfolio.count() and portfolio.first.is_visible() and time.monotonic() < deadline:
        try:
            portfolio.first.click(timeout=5000)
            settle()
            more = page.locator("[data-portfolio-show-remaining]")
            if more.count() and more.first.is_visible() and time.monotonic() < deadline:
                more.first.click(timeout=5000)
                settle()
        except Exception as error:
            issues.append({"portfolio_action": type(error).__name__})
    if tab.count() and tab.first.is_visible() and time.monotonic() < deadline:
        tab.first.click(timeout=5000)
        settle()
    component = page.locator('[data-vue-component="ReviewsApp"][data-props]').first
    try:
        props = json.loads(component.get_attribute("data-props")) if component.count() else {}
        profile_id = props.get("profileId")
        if (
            props.get("profileType") != "developer"
            or type(profile_id) is not int
            or profile_id <= 0
        ):
            issues.append("missing_freelancer_review_config")
            return
    except (ValueError, TypeError):
        issues.append("invalid_freelancer_review_config")
        return
    number, count = 1, 1  # Пагинация: предел берём из ответа первой страницы.
    while number <= count:
        if time.monotonic() >= deadline:
            issues.append("review_pagination_timeout")
            break
        found = [
            r
            for r in responses
            if review_page(r.get("url", ""), profile_id) == number and r.get("status") == 200
        ]
        if not found:
            control = component.get_by_role("button", name=str(number), exact=True)
            if not control.count():
                control = component.get_by_role("link", name=str(number), exact=True)
            try:
                if not control.count() or not control.first.is_visible():
                    issues.append({"review_page_not_loaded": number})
                    break
                control.first.click(
                    timeout=max(1, min(5000, int((deadline - time.monotonic()) * 1000)))
                )
                settle()
                found = [
                    r
                    for r in responses
                    if review_page(r.get("url", ""), profile_id) == number
                    and r.get("status") == 200
                ]
                if not found:
                    issues.append({"review_page_not_loaded": number})
                    break
            except Exception as error:
                issues.append({"review_page": number, "error": type(error).__name__})
                break
        try:
            value = json.loads(found[-1]["body"])
            if found[-1]["status"] != 200 or not valid_reviews(value):
                raise ValueError("Invalid review response")
            if number == 1:
                count = max(1, value["pageCount"])
            elif value["pageCount"] != count:
                issues.append("reviews_changed_during_collection")
                break
        except (ValueError, TypeError, KeyError):
            issues.append({"invalid_review_page": number})
            break
        number += 1


def parse_freelancer(raw):
    documents, issues = read_freelancer_json(raw)  # JSON: сначала данные самого сайта.
    data = parse_freelancer_json(documents, raw["url"])
    data["json_issues"] = issues
    missing = {x["work_id"]: {"title", "description"} - x.keys() for x in data["portfolio_items"]}
    html = parse_freelancer_html(
        raw["html"], raw["url"], missing={"name"} - data.keys(), portfolio_missing=missing
    )  # HTML: только недостающие поля.
    return pack_freelancer(raw, data, html)


def review_page(url, profile_id):
    endpoint = urlsplit(url)
    if endpoint.scheme != "https" or endpoint.netloc != "freelancehunt.com":
        return None
    if not re.fullmatch(
        r"/(?:ua/|en/|ru/)?profile/dofetchreviews/about/developer/profile/" + str(profile_id),
        endpoint.path,
    ):
        return None
    values = parse_qs(endpoint.query).get("page", ["1"])
    return int(values[0]) if len(values) == 1 and re.fullmatch(r"[1-9]\d*", values[0]) else None


def read_freelancer_json(raw):
    documents, issues = read_json_html(raw["html"])
    for response in raw.get("responses", []):
        endpoint = urlsplit(response.get("url", ""))
        if (
            endpoint.netloc != "freelancehunt.com"
            or "/dofetchreviews/about/developer/profile/" not in endpoint.path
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


def parse_freelancer_json(documents, url):
    _, username = freelancer_url(url)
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
                    and FREELANCER_URL.fullmatch(person["url"])
                    and freelancer_url(person["url"])[1] == username
                ):
                    result["profile_json"] = person
                    if isinstance(person.get("name"), str) and person["name"].strip():
                        result["name"] = person["name"]
        if (
            document.get("component") == "ReviewsApp"
            and isinstance(value, dict)
            and value.get("profileType") == "developer"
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
            freelancer = item.get("freelancer")
            if not isinstance(freelancer, dict) or freelancer.get("id") != result.get("profile_id"):
                issues.append("review_freelancer_mismatch")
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

    media_objects = []

    def media_nodes(value):
        if isinstance(value, list):
            for item in value:
                yield from media_nodes(item)
        elif isinstance(value, dict):
            types = value.get("@type", [])
            types = [types] if isinstance(types, str) else types
            if isinstance(types, list) and set(types) & {"ImageObject", "VideoObject"}:
                yield value
            yield from media_nodes(value.get("@graph", []))

    for document in documents:
        if document.get("kind") == "ld":
            media_objects.extend(media_nodes(document["data"]))
    result["portfolio_json"] = media_objects
    works = {}
    for media in media_objects:
        address = media.get("contentUrl")
        match = (
            re.search(r"/snippet/[^/]+/([1-9]\d*)/", address) if isinstance(address, str) else None
        )
        if not match:
            continue
        work_id = int(match[1])
        item = works.setdefault(work_id, {"work_id": work_id})
        for source, field in [
            ("name", "title"),
            ("description", "description"),
            ("contentUrl", "media_url"),
            ("datePublished", "published_at"),
        ]:
            if isinstance(media.get(source), str) and media[source].strip():
                item[field] = media[source]
    result["portfolio_items"] = list(works.values())
    return result


def pack_freelancer(raw, json_data, html_data):
    result = dict(html_data)
    for key in (
        "name",
        "profile_id",
        "profile_json",
        "reviews_config",
        "review_pages",
        "json_issues",
    ):
        if key in json_data:
            result[key] = json_data[key]
    if not result.get("name"):
        raise RuntimeError("Profile name missing in JSON and HTML")
    result["reviews"] = {**html_data["reviews"], **json_data.get("reviews", {})}
    apply_inferred(result, raw)
    result["observed_at"] = raw.get("fetched_at") or datetime.now(timezone.utc).isoformat()
    result["load"] = raw.get("load")
    result["sources"] = {
        "name": "json" if "name" in json_data else "html",
        "profile_id": "json" if "profile_id" in json_data else "missing",
        "reviews": result["reviews"]["source"],
    }
    media_json = json_data.get("portfolio_json", [])
    works = {item["work_id"]: dict(item) for item in html_data["portfolio"]["items"]}
    for media in json_data.get("portfolio_items", []):
        item = works.setdefault(
            media["work_id"],
            {
                "work_id": media["work_id"],
                "title": None,
                "description": None,
                "category": None,
                "preview_url": None,
                "likes": None,
                "views": None,
                "links": [],
            },
        )
        item.update(media)
    portfolio = {**html_data["portfolio"], "items": list(works.values()), "json_media": media_json}
    total = portfolio["advertised_count"]
    portfolio["complete"] = type(total) is int and len(works) == total
    portfolio["collected_count"] = len(works)
    for item in portfolio["items"]:
        item["source_url"] = next(
            (
                link["url"]
                for link in item.get("links", [])
                if re.fullmatch(
                    r"https://freelancehunt\.com/(?:ua/|en/|ru/)?showcase/work/[^/?#]+/"
                    + str(item["work_id"])
                    + r"\.html",
                    link["url"],
                )
            ),
            None,
        )
    portfolio["linked_count"] = sum(bool(item["source_url"]) for item in portfolio["items"])
    portfolio["links_complete"] = (
        portfolio["complete"] and portfolio["linked_count"] == portfolio["collected_count"]
    )
    result["portfolio"] = portfolio
    result["sources"]["portfolio"] = "json+html" if media_json else "html"
    return result


def parse_freelancer_html(html, url, missing=None, portfolio_missing=None):
    url, username = freelancer_url(url)
    missing = set(missing) if missing is not None else {"name"}
    soup = BeautifulSoup(html, "html.parser")
    body = soup.select_one("main")
    details = body.select_one(".profile-details") if body else None

    def text(node):
        return (
            " ".join(
                (
                    node.get("content", "")
                    if node.name == "meta"
                    else node.get_text(" ", strip=True)
                ).split()
            )
            if node
            else None
        )

    name = text(details.select_one(".name")) if details and "name" in missing else None
    if not details:
        raise RuntimeError("Profile content not verified")
    identity = details.select_one(".name a[href]")
    if not identity or freelancer_url(urljoin(url, identity["href"]))[1] != username:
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
    portfolio = []
    portfolio_missing = portfolio_missing or {}
    for item in body.select(
        "#portfolio-items article, #portfolio article.portfolio-item, #snippets article.portfolio-item"
    ):
        identity = (
            item if item.has_attr("data-snippet-id") else item.select_one("[data-snippet-id]")
        )
        if identity is None or not identity["data-snippet-id"].isdigit():
            continue
        work_id = int(identity["data-snippet-id"])
        missing_fields = portfolio_missing.get(work_id, {"title", "description"})
        picture = item.select_one("img[src]")
        portfolio.append(
            {
                "work_id": work_id,
                "title": (
                    text(item.select_one('[itemprop="name"]'))
                    if "title" in missing_fields
                    else None
                ),
                "description": (
                    text(item.select_one('[itemprop="description"]'))
                    if "description" in missing_fields
                    else None
                ),
                "category": text(item.select_one('[itemprop="keywords"]')),
                "preview_url": urljoin(url, picture["src"]) if picture else None,
                "media_url": None,
                "published_at": None,
                "likes": text(item.select_one(".badge--likes")),
                "views": text(item.select_one(".badge--views")),
                "links": links(item),
            }
        )
    reviews = body.select_one("#reviews")

    def advertised(selector):
        node = body.select_one(selector)
        match = re.search(r"\d+", text(node) or "")
        return int(match[0]) if match else None

    result = {
        "profile_id": None,
        "username": username,
        "role": "freelancer",
        "url": url,
        "observed_at": None,
        "language": soup.html.get("lang") if soup.html else None,
        "name": name,
        "location": text(location.parent) if location else None,
        "status": text(details.select_one(".badge")),
        "has_plus": bool(details.select_one('img[alt="Plus"]')),
        "statistics": statistics,
        "sections": sections,
        "projects": links(body, r"/project/[^/]+/\d+\.html$"),
        "portfolio": {
            "items": portfolio,
            "json_media": [],
            "advertised_count": advertised("#tab-portfolio"),
            "complete": False,
            "scope": "loaded_profile_page",
        },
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


@observe_shot
def shot_freelancer(url, *, fetch, on_raw=None):
    url, username = freelancer_url(url)
    if not callable(fetch) or on_raw is not None and not callable(on_raw):
        raise TypeError("Expected callable browser and optional raw callback")
    raw = fetch_freelancer(url, fetch=fetch)
    if on_raw is not None:
        on_raw(raw)
    if freelancer_url(raw["url"])[1] != username:
        raise RuntimeError("Redirected to another freelancer")
    return parse_freelancer(raw)


def save_freelancer(data, database, *, acquisition_id=None):
    _, name = freelancer_url(data["url"])
    with transaction(database) as db:
        receipt = SaveReceipt(db, acquisition_id, "freelancer", data)
        if receipt.found:
            return receipt.result
        save_person(db, "freelancer", data, name)
        works = [{**item, "source_work_id": item["work_id"]} for item in data["portfolio"]["items"]]
        link_works(db, works, data["observed_at"], freelancer=name)
        receipt.save(name)
    return name


def save_one_freelancer(data, database, acquisition_id):
    return save_freelancer(data, database, acquisition_id=acquisition_id)


def freelancer_leads_to(data):
    return [work["source_url"] for work in data["portfolio"]["items"] if work.get("source_url")]


def freelancer_complete(data):
    portfolio = data.get("portfolio") or {}
    return (
        profile_complete(data)
        and portfolio.get("complete") is True
        and portfolio.get("links_complete") is True
    )


KIND = Kind(
    kind="freelancer",
    path="freelancer",
    refresh="profile",
    shot=shot_freelancer,
    parse=parse_freelancer,
    save=save_one_freelancer,
    leads_to=freelancer_leads_to,
    complete=freelancer_complete,
)
