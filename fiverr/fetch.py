"""Fiverr site adapter: how to ask the gateway for Fiverr pages and CDN files.

The gateway does the network (gateway.py); parsers in kinds/ only parse. This file knows
Fiverr's side: which hosts are Fiverr's, that media lives on the Cloudinary CDN and comes in
8 MB ranges (one ranged GET must fit the gateway's request time), and what a media answer
must look like.
"""

from urllib.parse import urlsplit

from ..files import download
from ..gateway import HTTPFailure, fetch
from .urls import DOMAINS

MEDIA_HOSTS = ("fiverr-res.cloudinary.com",)


def get(url):
    """One Fiverr page or API answer; HTTPFailure for an error status or a foreign redirect."""
    response = fetch(url)
    if urlsplit(response.url).hostname not in DOMAINS:
        raise HTTPFailure(
            "Redirect outside Fiverr", body=response.body, status_code=302, url=response.url
        )
    return response


def ranged(url, headers):
    return fetch(url, headers=headers)


def media(url, *, get=None):
    """(bytes, content type) of a whole CDN file, read in ranges (files.download)."""
    return download(url, hosts=MEDIA_HOSTS, get=get or ranged)
