"""Upwork site adapter: how to ask the gateway for Upwork pages.

The gateway does the network, sessions, Cloudflare and CAPTCHA (gateway.py); parsers only
parse. This file knows Upwork's side: its hosts, and that a 403 job page which says the job
is private is the job's page (kinds/job.py saves it as private), not a refusal of the route.
"""

from urllib.parse import urlsplit

from collector.gateway import HTTPFailure, Response, fetch
from .kinds.job import private_listing
from .urls import DOMAINS


def get(url):
    try:
        response = fetch(url)
    except HTTPFailure as error:
        if error.status_code == 403 and private_listing(error.body, url):
            return Response(
                status=403, url=error.url or url, body=error.body, headers=error.headers or {}
            )
        raise
    if urlsplit(response.url).hostname not in DOMAINS:
        raise HTTPFailure(
            "Redirect outside Upwork", body=response.body, status_code=302, url=response.url
        )
    return response
