"""Fiverr site adapter: how to ask the gateway for Fiverr pages and CDN files.

The gateway does the network (gateway.py); parsers in kinds/ only parse. This file knows
Fiverr's side: which hosts are Fiverr's, that media lives on the Cloudinary CDN and comes in
8 MB ranges (one ranged GET must fit the gateway's request time), and what a media answer
must look like.
"""

from urllib.parse import urlsplit

from collector.files import download
from collector.gateway import HTTPFailure, Response, fetch
from collector.model import ParseError
from .urls import DOMAINS, NO_PORTFOLIO, gig_url, portfolio_index

MEDIA_HOSTS = ("fiverr-res.cloudinary.com",)


def get(url):
    """One Fiverr page or API answer; HTTPFailure for an error status, a foreign redirect or a
    gig that is gone."""
    try:
        response = fetch(url)
    except HTTPFailure as error:
        # The portfolio API answers 404 for a seller without a portfolio (seen 07.12.2026):
        # the seller's answer "no portfolio", a fact to save, not a failure.
        if error.status_code == 404 and portfolio_index(url):
            return Response(status=404, url=error.url or url, body=NO_PORTFOLIO, headers={})
        raise
    if urlsplit(response.url).hostname not in DOMAINS:
        raise HTTPFailure(
            "Redirect outside Fiverr", body=response.body, status_code=302, url=response.url
        )
    # Fiverr sends a removed or paused gig to its category page with 200 (13 gigs on 14.12.2026,
    # issue #23): the gig is gone, as with 410. Its category page is not kept as the incident's
    # body: the redirect target explains it.
    if is_gig(url) and urlsplit(response.url).path.startswith("/categories/"):
        raise HTTPFailure("Gig redirected to its category", status_code=410, url=response.url)
    return response


def is_gig(url):
    try:
        gig_url(url)
    except ParseError:
        return False
    return True


def ranged(url, headers):
    return fetch(url, headers=headers)


def media(url, *, get=None):
    """(bytes, content type) of a whole CDN file, read in ranges (files.download)."""
    return download(url, hosts=MEDIA_HOSTS, get=get or ranged)
