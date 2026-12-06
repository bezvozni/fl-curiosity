"""Upwork site adapter: how to ask the gateway for Upwork pages.

The gateway does the network, sessions, Cloudflare and CAPTCHA (gateway.py); parsers only
parse. This file knows Upwork's side: its hosts, and that a 403 job page which says the job
is private is a final answer about the job, not a refusal of the route.
"""

from urllib.parse import urlsplit

from ..gateway import HTTPFailure, Pace, fetch
from . import parser

# STUB until the gateway paces Upwork itself (docs/gateway-requests.md, request 2; gateway
# issues #49 and #50): about one
# request per 15 s on each of 8 exits was the old per-IP rule, so one start every 2 s.
PACE = Pace(2)


def get(url):
    PACE.wait()
    try:
        response = fetch(url)
    except HTTPFailure as error:
        if error.status_code == 403 and parser.private_listing(error.body, url):
            raise HTTPFailure(
                parser.JOB_PRIVATE, body=error.body, status_code=403, headers=error.headers
            ) from None
        raise
    if urlsplit(response.url).hostname not in parser.DOMAINS:
        raise HTTPFailure("Redirect outside Upwork", body=response.body, status_code=302)
    return response
