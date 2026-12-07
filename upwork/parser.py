"""Canonical Upwork entry point (ADR-0002): parse(body, url, kind) -> Page.

Each page kind parses in its own module in kinds/ (job, search, category, directory); text
fields shared by cards and job pages are in fields.py, server state in nuxt.py and URL rules
in urls.py. parse() here only picks the kind and wraps its result in the shared Page.
"""

from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..model import Page, Request
from .kinds import category, directory, job, search
from .urls import BASE, DOMAINS, start_url

NAME = "upwork"


def parse(body: bytes, url: str, kind="listing"):
    soup = BeautifulSoup(body.decode("utf-8-sig"), "html.parser")
    if kind == "detail":
        return Page(records=[job.read(soup, url)], followups=[])
    if directory.matches(url):
        return Page(records=[], followups=[Request(url=u) for u in directory.read(soup, url)])
    if category.matches(url):
        jobs = category.read(soup, url)
        followups = [
            Request(
                url=r.data["source"].get("native_url")
                or urljoin(url, r.data["source"].get("url", r.url)),
                kind="detail",
            )
            for r in jobs
        ]
        return Page(records=jobs, followups=followups)
    jobs, next_url = search.read(soup, url)
    followups = [Request(url=r.url, kind="detail") for r in jobs]
    if next_url:
        followups.append(Request(url=next_url))
    return Page(records=jobs, followups=followups)


__all__ = ("NAME", "DOMAINS", "BASE", "start_url", "parse")
