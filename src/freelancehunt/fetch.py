"""Freelancehunt site adapter: how to ask the gateway for Freelancehunt pages, API and files.

The gateway does the network, sessions, Cloudflare and CAPTCHA (gateway.py); kinds only parse.
This file knows Freelancehunt's side: its hosts, that the reviews endpoint answers JSON only
to a request that looks like the site's own script (XHR), and that attachments and portfolio
files live on content.freelancehunt.com and may be any type of file.

Not ported from the browser-era collector: YouTube portfolio videos (yt-dlp through a gateway
proxy, docs/gateway-contract.md) - their URLs are kept in work_media.
"""

from urllib.parse import urlsplit

from collector.files import download
from collector.gateway import HTTPFailure, fetch
from .urls import REVIEWS_URL, bare

HOSTS = ("freelancehunt.com", "api.freelancehunt.com")
FILE_HOSTS = ("content.freelancehunt.com",)
REVIEW_HEADERS = {"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"}


def get(url):
    """A page of freelancehunt.com, an API answer or a reviews endpoint page."""
    headers = REVIEW_HEADERS if REVIEWS_URL.fullmatch(bare(url)) else None
    response = fetch(url, headers=headers)
    if urlsplit(response.url).hostname not in HOSTS:
        raise HTTPFailure(
            "Redirect outside Freelancehunt",
            body=response.body,
            status_code=302,
            url=response.url,
        )
    return response


def ranged(url, headers):
    return fetch(url, headers=headers)


def media(url, *, get=None):
    """(bytes, content type) of an attachment or a portfolio file, any type of file."""
    return download(url, hosts=FILE_HOSTS, get=get or ranged, any_type=True)
