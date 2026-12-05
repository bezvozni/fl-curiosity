"""Portfolio work card and its media: request, parse, shot, save, registration."""

import re
import time
from urllib.parse import parse_qs, urljoin, urlsplit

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
from ..kind import Kind
from ..urls import SHOWCASE_URL, youtube_url
from .project import read_project_json

UPSERT_WORK = """
INSERT INTO works(work_id,freelancer_login,project_id,bid_id,title,description,source_url,
                  data_json,content_hash,first_seen_at,observed_at,last_seen_at)
VALUES(:work_id,:freelancer_login,:project_id,:bid_id,:title,:description,:source_url,
       :data_json,:content_hash,:observed_at,:observed_at,:observed_at)
ON CONFLICT(work_id) DO UPDATE SET
    freelancer_login=coalesce(excluded.freelancer_login, works.freelancer_login),
    project_id=coalesce(excluded.project_id, works.project_id),
    bid_id=coalesce(excluded.bid_id, works.bid_id),
    title=excluded.title, description=excluded.description,
    source_url=coalesce(excluded.source_url, works.source_url),
    data_json=excluded.data_json, content_hash=excluded.content_hash,
    observed_at=excluded.observed_at,
    last_seen_at=max(works.last_seen_at, excluded.last_seen_at)
WHERE works.observed_at IS NULL OR excluded.observed_at >= works.observed_at
"""


def fetch_showcase(url, *, fetch):
    return fetch(
        url,
        ready='main article[itemtype*="CreativeWork"]',
        prepare=prepare_portfolio,
        select_request=lambda r: urlsplit(r.url).hostname == "freelancehunt.com"
        and "/cdn-cgi/" not in r.url,
    )


CONTENT = 'main article[itemtype*="CreativeWork"] > .widgets'


def prepare_portfolio(page, responses, issues, settle, deadline):
    content = page.locator(CONTENT).first
    media = content.locator("iframe, video, audio, object, embed, img, a.photoswipe")
    actions = []
    for index in range(min(media.count(), 40)):
        if time.monotonic() >= deadline - 2:
            issues.append("portfolio_reveal_timeout")
            break
        node = media.nth(index)
        if node.is_visible():
            node.evaluate("""async n => {
                n.scrollIntoView({behavior:'smooth', block:'center'});
                const end=performance.now()+1200;
                do {
                    await new Promise(resolve=>setTimeout(resolve,50));
                    const r=n.getBoundingClientRect();
                    if(r.top<innerHeight && r.bottom>0) return;
                } while(performance.now()<end);
            }""")  # Ленивая загрузка: показываем элемент, не меняем его src.
            actions.append({"action": "reveal", "index": index})
    if media.count() > 40:
        issues.append("portfolio_reveal_limit")
    settle()
    inspection = content.evaluate("""(node) => ({
        elements: [...node.querySelectorAll('iframe,video,audio,object,embed,img,a.photoswipe')].map(n => ({
            tag:n.tagName.toLowerCase(), url:n.currentSrc || n.src || n.data || n.href || null,
            lazy_url:n.getAttribute('data-src'), type:n.getAttribute('type'), title:n.title || n.alt || null
        })),
        controls: [...node.querySelectorAll('button,[role=button]')].map(n => ({
            tag:n.tagName.toLowerCase(), text:n.innerText, action:n.getAttribute('data-action'),
            label:n.getAttribute('aria-label')
        }))
    })""") | {"actions": actions}
    if inspection["controls"]:
        issues.append({"portfolio_controls_need_handler": inspection["controls"]})
    return inspection


def parse_showcase(raw):
    work_id = int(SHOWCASE_URL.fullmatch(raw["url"])[1])
    documents, issues = read_project_json(raw)
    data = parse_showcase_json(documents, work_id)
    html = parse_showcase_html(raw["html"], raw["url"])
    title = data.get("title") or html["title"]
    if not title or not html["freelancer"]:
        raise RuntimeError("Portfolio title or owner missing")
    files, references = {}, {}
    for item in data["files"] + html["files"] + html["references"]:
        target = item["url"]
        youtube = youtube_url(target)
        if youtube:
            files.setdefault(
                youtube,
                dict(
                    item,
                    url=youtube,
                    discovered_url=target,
                    provider="youtube",
                    role="external_video",
                ),
            )
        elif urlsplit(target).hostname == "content.freelancehunt.com":
            files.setdefault(target, item)
        else:
            references.setdefault(
                target, dict(item, kind="unsupported_external", status="unhandled")
            )
    issues.extend(html["issues"])
    return {
        "kind": "showcase",
        "source_url": raw["url"],
        "source_id": work_id,
        "title": title,
        "description": data.get("description") or html["description"],
        "freelancer": html["freelancer"],
        "employer": None,
        "project_id": None,
        "project_url": None,
        "bid_id": None,
        "observed_at": raw["fetched_at"],
        "files": list(files.values()),
        "references": list(references.values()),
        "native_json": data["native_json"],
        "inspection": raw.get("interaction"),
        "issues": issues,
        "load": raw.get("load"),
        "access": "public",
        "complete": not issues and not references and raw.get("load", {}).get("complete", False),
        "sources": {"media": "json+html", "owner": "html"},
        "scope": "files_exposed_on_work_page",
    }


def parse_showcase_json(documents, work_id):
    result = {"files": [], "native_json": []}
    pending = list(documents)
    for value in pending:
        if isinstance(value, list):
            pending.extend(value)
        elif isinstance(value, dict):
            if "@graph" in value:
                pending.append(value["@graph"])
            kind = value.get("@type")
            if kind not in ("ImageObject", "VideoObject", "AudioObject", "CreativeWork"):
                continue
            address = value.get("contentUrl", "")
            canonical = value.get("url", "")
            if not (
                isinstance(address, str)
                and f"/{work_id}/" in address
                or isinstance(canonical, str)
                and canonical.endswith(f"/{work_id}.html")
            ):
                continue
            result["native_json"].append(value)
            if value.get("name"):
                result.setdefault("title", value["name"])
            if value.get("description"):
                result.setdefault("description", value["description"])
            for media_url in (address, value.get("embedUrl")):
                if isinstance(media_url, str) and media_url.startswith("https://"):
                    result["files"].append(
                        {
                            "url": media_url,
                            "name": value.get("name"),
                            "role": "original",
                            "source": "json",
                        }
                    )
    return result


def parse_showcase_html(html, url):
    soup = BeautifulSoup(html, "html.parser")
    article = soup.select_one('main article[itemtype*="CreativeWork"]')
    if article is None:
        raise RuntimeError("Portfolio content missing")

    def text(selector):
        node = article.select_one(selector)
        return node.get_text(" ", strip=True) if node else None

    owner = article.select_one('[itemprop="author"] [itemprop="url"]')
    name = article.select_one('[itemprop="author"] [itemprop="name"]')
    owner_url = owner.get("content") if owner else None
    if not owner_url or not re.fullmatch(
        r"https://freelancehunt\.com/(?:ua/|en/|ru/)?freelancer/[^/?#\s]+\.html", owner_url
    ):
        raise RuntimeError("Portfolio owner identity missing")
    files, refs, issues = {}, [], []
    for node in article.select(
        "video source[src],video[src],audio source[src],audio[src],a[href],img[src],iframe,object,embed"
    ):
        address = node.get("href") or node.get("src") or node.get("data") or node.get("data-src")
        if not address:
            if node.name in ("iframe", "object", "embed"):
                issues.append({"unresolved_embed": node.name})
            continue
        target = urljoin(url, address)
        parsed = urlsplit(target)
        if parsed.hostname == "freelancehunt.com" and parsed.path.rstrip("/").endswith("/out"):
            target = parse_qs(parsed.query).get("url", [target])[0]
        if urlsplit(target).scheme not in ("http", "https"):
            if node.name in ("iframe", "object", "embed"):
                issues.append({"unsupported_embed_scheme": urlsplit(target).scheme})
            continue
        host = urlsplit(target).hostname
        if host == "content.freelancehunt.com" and "/snippet/" in target:
            role = "preview" if "/cdn-cgi/" in target else "original"
            files.setdefault(
                target,
                {
                    "url": target,
                    "name": node.get("download") or node.get("alt") or text("h1"),
                    "role": role,
                    "source": "html",
                },
            )
        elif node.name in (
            "a",
            "iframe",
            "object",
            "embed",
            "img",
            "video",
            "audio",
            "source",
        ) and host not in ("freelancehunt.com", "content.freelancehunt.com"):
            refs.append(
                {
                    "url": target,
                    "name": node.get("title") or node.get_text(" ", strip=True) or text("h1"),
                    "source": "html",
                    "element": node.name,
                }
            )
    originals = {
        urlsplit(x["url"]).path.split("/snippet/")[-1]
        for x in files.values()
        if x["role"] == "original"
    }
    files = [
        x
        for x in files.values()
        if x["role"] != "preview" or urlsplit(x["url"]).path.split("/snippet/")[-1] not in originals
    ]
    return {
        "title": text("h1"),
        "description": text('[itemprop="description"]'),
        "freelancer": {"url": owner_url, "name": name.get("content") if name else None},
        "files": files,
        "references": refs,
        "issues": issues,
    }


@observe_shot
def shot_showcase(url, *, fetch, on_raw=None):
    match = SHOWCASE_URL.fullmatch(url) if isinstance(url, str) else None
    if not match:
        raise ValueError("Expected a Freelancehunt showcase work URL")
    raw = fetch_showcase(url.split("#")[0], fetch=fetch)
    if on_raw:
        on_raw(raw)
    actual = SHOWCASE_URL.fullmatch(raw["url"])
    if not actual or actual[1] != match[1]:
        raise RuntimeError("Portfolio identity changed")
    return parse_showcase(raw)


def save_showcase(data, *, database, root=ROOT, acquisition_id=None):
    """Save a portfolio work page with its files."""
    if data["kind"] != "showcase":
        raise ValueError("Expected portfolio")
    work_id = positive_id(data["source_id"], "work")
    observed = data["observed_at"]
    with transaction(database) as db:
        receipt = SaveReceipt(db, acquisition_id, "showcase", data)
        if receipt.found:
            return receipt.result
        owner = None
        if data.get("freelancer"):
            person = data["freelancer"]
            owner = link_person(db, "freelancer", person["url"], person.get("name"), observed)
        if data.get("employer"):
            person = data["employer"]
            link_person(db, "employer", person["url"], person.get("name"), observed)
        content = {
            key: value for key, value in data.items() if key not in ("downloads", "showcase")
        }
        content["attachment"] = attachment_snapshot(data)
        db.execute(
            UPSERT_WORK,
            {
                "work_id": work_id,
                "freelancer_login": owner,
                "project_id": data.get("project_id"),
                "bid_id": data.get("bid_id"),
                "title": data.get("title"),
                "description": data.get("description"),
                "source_url": data.get("source_url"),
                "data_json": encode(content),
                "content_hash": content_hash(content),
                "observed_at": observed,
            },
        )
        journal(db, "work", work_id, content, observed)
        link_works(
            db,
            data.get("showcase", []),
            observed,
            project_id=data.get("project_id"),
            bid_id=data.get("bid_id"),
        )
        save_downloads(db, data, "work", work_id, root)
        receipt.save(work_id)
    return work_id


def save_one_showcase(data, database, acquisition_id):
    return save_showcase(data, database=database, acquisition_id=acquisition_id)


KIND = Kind(
    kind="showcase",
    path="showcase/work",
    refresh="portfolio",
    shot=shot_showcase,
    parse=parse_showcase,
    save=save_one_showcase,
    leads_to=lambda data: [],
    complete=lambda data: data.get("complete") is True,
    url_field="source_url",
    media=True,
)
