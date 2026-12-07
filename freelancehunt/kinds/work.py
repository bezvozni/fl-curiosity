"""Portfolio work page (/showcase/work/<slug>/<id>.html): the work, its freelancer and media.

The original files on content.freelancehunt.com go to the media workers (downloads/
freelancehunt beside the databases); previews and thumbnails are not taken. A YouTube video is
noted with its URL and not downloaded: that needs a gateway proxy for yt-dlp, which the
gateway does not offer yet (docs/gateway-requests.md, request 3).
"""

import json
import mimetypes
from urllib.parse import parse_qs, urljoin, urlsplit

from bs4 import BeautifulSoup

from ...kind import Kind
from ...model import ParseError
from ...results import Seen
from ...results import saving
from ..fields import integer, text, utc
from ..urls import profile_url, work_url, youtube_url

ARTICLE = 'main article[itemtype*="CreativeWork"]'
MEDIA = (
    "video source[src], video[src], audio source[src], audio[src], a[href], img[src], "
    "iframe[src], object[data], embed[src]"
)
FILES_HOST = "content.freelancehunt.com"
NOT_ORIGINAL = ("/thumb/", "/cdn-cgi/")
KINDS = {"video": "video", "audio": "audio", "image": "image"}


def matches(url):
    try:
        work_url(url)
    except ValueError:
        return False
    return True


def media_type(node, url):
    if node.name in ("video", "audio"):
        return node.name
    if node.name == "source":
        parent = node.find_parent(["video", "audio"])
        if parent is not None:
            return parent.name
    guessed = (mimetypes.guess_type(urlsplit(url).path)[0] or "").split("/")[0]
    return KINDS.get(guessed, "file")


def media(article, url):
    found = {}
    for node in article.select(MEDIA):
        address = node.get("src") or node.get("href") or node.get("data")
        target = urljoin(url, address)
        parts = urlsplit(target)
        if parts.hostname == "freelancehunt.com" and parts.path.rstrip("/").endswith("/out"):
            target = parse_qs(parts.query).get("url", [target])[0]
            parts = urlsplit(target)
        video = youtube_url(target)
        if video:
            found.setdefault(video, "youtube")
        elif (
            parts.hostname == FILES_HOST
            and "/snippet/" in parts.path
            and not parts.path.startswith(NOT_ORIGINAL)
        ):
            found.setdefault(target, media_type(node, target))
    return [{"media_type": kind, "url": address} for address, kind in found.items()]


def uploaded(soup):
    """uploadDate of the page's JSON-LD media object, in UTC."""
    for node in soup.select('script[type="application/ld+json"]'):
        try:
            value = json.loads(node.get_text())
        except ValueError:
            continue
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, dict) and item.get("uploadDate"):
                return utc(item["uploadDate"])
    return None


def views(article):
    for counter in article.select('[itemprop="interactionStatistic"]'):
        kind = counter.select_one('[itemprop="interactionType"]')
        if kind is not None and "ViewAction" in (kind.get("content") or ""):
            return integer(
                (counter.select_one('[itemprop="userInteractionCount"]') or {}).get("content")
            )
    return None


def parse(body, url):
    url, work_id = work_url(url)
    soup = BeautifulSoup(body, "html.parser")
    article = soup.select_one(ARTICLE)
    if article is None:
        raise ParseError("freelancehunt_work_page_without_work")
    owner = article.select_one('[itemprop="author"] [itemprop="url"]')
    try:
        freelancer = profile_url(owner.get("content"), "freelancer")[2] if owner else None
    except ValueError:
        freelancer = None
    if freelancer is None:
        raise ParseError("freelancehunt_work_page_without_freelancer")
    description = article.select_one('[itemprop="description"]')
    published = article.select_one('[itemprop="datePublished"]')
    return {
        "work_id": work_id,
        "url": url,
        "freelancer_login": freelancer,
        "title": text(article.select_one('[itemprop="headline"]')),
        "description": description.get_text("\n", strip=True) if description else None,
        "category": text(article.select_one('[itemprop="genre"]')),
        "published_on": published.get("content") if published is not None else None,
        "uploaded_at": uploaded(soup),
        "views": views(article),
        "media": media(article.select_one("section") or article, url),
    }


def records(data):
    row = {key: value for key, value in data.items() if key not in ("work_id", "media")}
    lists = {"work_media": [{"position": n, **item} for n, item in enumerate(data["media"])]}
    return [Seen("work", data["work_id"], row, lists)]


save = saving(records)


def files(data):
    """The work's own files to download (YouTube videos are not files)."""
    return [item["url"] for item in data["media"] if item["media_type"] != "youtube"]


KIND = Kind(
    kind="work",
    task="detail",
    matches=matches,
    parse=parse,
    save=save,
    leads_to=lambda data: [],
    complete=lambda data: bool(data["media"]),
)
