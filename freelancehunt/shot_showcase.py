import re
from urllib.parse import urlsplit, urljoin, parse_qs
from bs4 import BeautifulSoup
from .shot_project import read_project_json
from .shot_spec.portfolio import prepare_portfolio
from .shot_spec.youtube import youtube_url
from .diagnostics import observe_shot

SHOWCASE_URL = re.compile(
    r"https://freelancehunt\.com/(?:ua/|en/|ru/)?showcase/work/[^/?#\s]+/([1-9]\d*)\.html(?:[?#][^\s]*)?"
)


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


def fetch_showcase(url, *, fetch):
    return fetch(
        url,
        ready='main article[itemtype*="CreativeWork"]',
        prepare=prepare_portfolio,
        select_request=lambda r: urlsplit(r.url).hostname == "freelancehunt.com"
        and "/cdn-cgi/" not in r.url,
    )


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


###############################################################################
# HTML
###############################################################################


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
