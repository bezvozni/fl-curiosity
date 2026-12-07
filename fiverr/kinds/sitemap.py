"""Official sitemaps (XML or gzip): child sitemaps, gig URLs, seller profiles or tag listings.

Only primary <loc> elements count; an image loc is never a gig. Discovery reads sitemaps;
nothing is saved to the database from them.
"""

import gzip
import re
from urllib.parse import urlsplit
import io
import xml.etree.ElementTree as ET

from ...model import ParseError
from ..urls import SITEMAP_PATH, gig_url, public_url, search_url, seller_url, sitemap_url
from ..discovery import DiscoveryResult, Followup, Gig, unique_gigs
from ...results import saving
from ...kind import Kind

NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
MAX_XML_BYTES = 64 * 1024 * 1024


def parse_sitemap(body, url):
    url, family = sitemap_url(url)
    if not isinstance(body, bytes):
        raise ParseError("discovery_xml_requires_bytes")
    if body.startswith(b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as source:
                body = source.read(MAX_XML_BYTES + 1)
        except (OSError, EOFError):
            raise ParseError("discovery_invalid_gzip") from None
    if len(body) > MAX_XML_BYTES:
        raise ParseError("discovery_unsafe_or_large_xml")
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ParseError("discovery_unsupported_xml_encoding") from None
    if "\x00" in text or "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise ParseError("discovery_unsafe_or_large_xml")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise ParseError("discovery_invalid_xml") from None
    gigs, followups, skipped = [], [], 0
    if root.tag == NS + "sitemapindex":
        for item in root:
            if item.tag != NS + "sitemap":
                raise ParseError("discovery_unexpected_sitemap_entry")
            loc = item.find(NS + "loc")
            child, child_family = sitemap_url(loc.text if loc is not None else None)
            if child_family != family:
                raise ParseError("discovery_sitemap_family_mismatch")
            followups.append(Followup("sitemap", child))
    elif root.tag == NS + "urlset":
        for index, item in enumerate(root):
            if item.tag != NS + "url":
                raise ParseError("discovery_unexpected_sitemap_entry")
            loc = item.find(NS + "loc")
            address = public_url(loc.text if loc is not None else None)
            if family == "gigs":
                try:
                    target = gig_url(address)
                except ParseError:
                    skipped += 1
                else:
                    gigs.append(Gig(target, evidence=f"url[{index}].loc"))
            else:
                validator, method = (
                    (seller_url, "seller") if family == "users" else (search_url, "search")
                )
                try:
                    target = validator(address)
                except ParseError:
                    skipped += 1
                else:
                    followups.append(Followup(method, target))
    else:
        raise ParseError("discovery_unknown_sitemap_schema")
    limitations = ["One published sitemap document; not proof of all active Fiverr gigs."]
    if skipped:
        limitations.append(f"Skipped {skipped} non-target primary URLs; see the sitemap family.")
    return DiscoveryResult(
        "sitemap",
        url,
        unique_gigs(gigs),
        tuple(dict.fromkeys(followups)),
        "not_applicable",
        tuple(limitations),
    )


def matches(url):
    return re.fullmatch(SITEMAP_PATH, urlsplit(url).path) is not None


def parse(body, url):
    return parse_sitemap(body, url).to_dict()


def records(data):
    return []


save = saving(records)


def leads_to(data):
    return [*(item["url"] for item in data["followups"]), *(g["url"] for g in data["gigs"])]


def complete(data):
    return True


KIND = Kind("sitemap", "listing", matches, parse, save, leads_to, complete)
