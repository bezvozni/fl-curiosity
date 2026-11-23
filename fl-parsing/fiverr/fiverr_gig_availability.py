"""Recognize an explicit Fiverr unavailability notice, never infer it from missing fields."""

import json
from pathlib import Path
from urllib.parse import urlsplit
from bs4 import BeautifulSoup

NOTICE = "The Gig you were looking for is no longer available."


def unavailable_evidence(html):
    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", id="perseus-initial-props")
    if script is None:
        return None
    try:
        data = json.loads(script.get_text())
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    general = data.get("general") or {}
    if not isinstance(general, dict) or general.get("gigId"):
        return None
    canonical = soup.find("link", rel="canonical")
    target = canonical.get("href", "") if canonical else ""
    parsed = urlsplit(target)
    if parsed.scheme != "https" or parsed.hostname != "www.fiverr.com":
        return None
    # Fiverr can redirect unavailable gigs either to a category or its homepage.
    # In both cases require the explicit visible notice and absence of a gig ID.
    if parsed.path not in ("", "/") and not parsed.path.startswith("/categories/"):
        return None
    title = soup.title.get_text() if soup.title else None
    for node in soup(["script", "style", "noscript"]):
        node.decompose()
    text = " ".join(soup.stripped_strings)
    if NOTICE not in text:
        return None
    return {
        "status": "unavailable",
        "evidence": "explicit_fiverr_notice",
        "notice": NOTICE,
        "canonical": target,
        "page_title": title,
    }


def classify_saved(raw):
    if raw.get("ok") or raw.get("transport", {}).get("http_status") != 200:
        return None
    if raw.get("error") not in ("missing_or_invalid_gigId", "gig_unavailable"):
        return None
    path = raw.get("raw_file")
    return unavailable_evidence(Path(path).read_text(encoding="utf-8")) if path else None
