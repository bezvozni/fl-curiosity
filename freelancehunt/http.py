"""HTTP acquisition of the existing raw-shot format on one owned Hub session.

Only observed review endpoints are expanded. Browser callbacks are never run;
unknown actions and dynamic media remain explicitly unresolved.
"""

from contextlib import contextmanager
from copy import deepcopy
import base64
from datetime import datetime, timezone
import json
import re
import time
from types import SimpleNamespace
from urllib.parse import parse_qsl, urlencode, urlsplit

from bs4 import BeautifulSoup

from .empty_reviews import inferred_empty
from ..files import IncompleteFile
from ..model import BlockedError, ParseError
from ..network import proxy_options
from ..transport import HTTPFailure, HubTransport, validate_url
from .shot_employer import valid_reviews

DOMAINS = (
    "freelancehunt.com",
    "content.freelancehunt.com",
    "youtube.com",
    "www.youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
    "googlevideo.com",
    "ytimg.com",
)
DOCUMENT_LIMIT = 16 * 1024 * 1024
FILE_LIMIT = 256 * 1024 * 1024


def _identity(url):
    parts = urlsplit(url)
    path = re.sub(r"^/(?:ua|ru|en)/", "/", parts.path)
    if re.fullmatch(r"/(?:project|showcase/work)/[^/]+/[1-9]\d*\.html", path):
        return path.split("/")[1], path.rsplit("/", 1)[1]
    pairs = [(k, v) for k, v in parse_qsl(parts.query) if k != "__cf_chl_rt_tk"]
    if re.fullmatch(r"/profile/dofetchreviews/about/(?:employer|developer)/profile/[1-9]\d*", path):
        pairs = [(k, v) for k, v in pairs if not (k == "page" and v == "1")]
    return path.rstrip("/"), tuple(sorted(pairs))


class HttpFetch:
    def __init__(
        self,
        transport,
        *,
        max_review_pages=100,
        max_review_items=100000,
        max_review_seconds=120,
        youtube_reader=None,
    ):
        if type(max_review_pages) is not int or max_review_pages < 1:
            raise ValueError("invalid_review_page_limit")
        if type(max_review_items) is not int or max_review_items < 1 or max_review_seconds <= 0:
            raise ValueError("invalid_review_collection_limit")
        self.transport = transport
        self.max_review_pages, self.max_review_items = max_review_pages, max_review_items
        self.max_review_seconds, self.youtube_reader = max_review_seconds, youtube_reader
        self.latest = None
        self.lease_id = None

    def _lifetime(self, seconds=None):
        route = getattr(self.transport, "route", None)
        deadline = getattr(self.transport, "deadline", None)
        if route and deadline is not None:
            required = (
                seconds if seconds is not None else getattr(self.transport, "timeout", 35) + 15
            )
            # HubTransport would normally rotate an expiring session. A raw-shot
            # expansion must fail instead of changing lease/IP halfway through.
            if time.monotonic() + required >= deadline:
                raise RuntimeError("hub_lease_expired")
        if route and self.lease_id is not None and route.get("lease_id") != self.lease_id:
            raise RuntimeError("http_session_lease_changed")

    def _get(self, url, *, domains, limit, headers=None):
        validate_url(url, domains)
        self._lifetime()
        previous = getattr(self.transport, "max_body_bytes", DOCUMENT_LIMIT)
        self.transport.max_body_bytes = limit
        try:
            body, status, effective = self.transport.get(
                url, **({"headers": headers} if headers is not None else {})
            )
        finally:
            self.transport.max_body_bytes = previous
        route = getattr(self.transport, "route", None)
        if route:
            current = route.get("lease_id")
            if self.lease_id is not None and current != self.lease_id:
                raise RuntimeError("http_session_lease_changed")
            self.lease_id = current
        validate_url(effective, domains)
        if len(body) > limit:
            raise HTTPFailure("HTTP body exceeds byte limit", permanent=True)
        if HubTransport._challenge(body, getattr(self.transport, "last_headers", {})):
            raise BlockedError("freelancehunt_http_challenge")
        if not 200 <= status < 300:
            raise HTTPFailure(
                "HTTP " + str(status),
                body=body,
                status_code=status,
                blocked=status in (401, 403),
                permanent=400 <= status < 500 and status not in (408, 429),
            )
        return body, status, effective

    def __call__(self, url, *, ready=None, select_request=None, prepare=None):
        body, status, effective = self._get(
            url, domains=("freelancehunt.com",), limit=DOCUMENT_LIMIT
        )
        if _identity(url) != _identity(effective):
            raise ParseError("freelancehunt_http_document_identity_changed")
        soup = BeautifulSoup(body.decode("utf-8-sig"), "html.parser")
        issues = []
        if ready and soup.select_one(ready) is None:
            issues.append({"readiness_missing": ready})
        raw = {
            "requested_url": url,
            "url": effective,
            "html": body.decode("utf-8-sig"),
            "body_b64": base64.b64encode(body).decode("ascii"),
            "responses": [],
            "document_statuses": [status],
            "fetched_at": datetime.now(timezone.utc).isoformat(),
            "interaction": {
                "mode": "http",
                "browser_prepare_executed": False,
                "http_steps": [],
                "unresolved": [],
            },
            "load": {
                "complete": not issues,
                "issues": issues,
                "pending_requests": 0,
                "scope": "document_and_known_http_sources",
            },
        }
        acceptance = getattr(self.transport, "challenge_acceptance", None)
        if acceptance is not None:
            raw["interaction"]["challenge_acceptance"] = deepcopy(acceptance)
        self.latest = raw
        if prepare is not None:
            self._prepare(raw, soup, prepare, select_request)
        self._dynamic(raw, soup)
        raw["load"]["complete"] = not raw["load"]["issues"]
        return raw

    def paginate(self, url, **options):
        if self.latest is None:
            raise RuntimeError("Open the first page before pagination")
        return self(url, **options)

    def current(self):
        if self.latest is None:
            raise RuntimeError("No page has been fetched")
        return self.latest

    def spec(self, action, *, ready=None, select_request=None):
        raw = self.current()
        soup = BeautifulSoup(raw["html"], "html.parser")
        if ready and soup.select_one(ready) is None:
            raw["load"]["issues"].append({"readiness_missing": ready})
        self._prepare(raw, soup, action, select_request)
        self._dynamic(raw, soup)
        raw["load"]["complete"] = not raw["load"]["issues"]
        return raw

    @staticmethod
    def _issue(raw, code):
        if code not in raw["load"]["issues"]:
            raw["load"]["issues"].append(code)

    def _prepare(self, raw, soup, action, predicate):
        name = getattr(action, "__name__", "")
        if name in ("prepare_employer", "prepare_freelancer"):
            self._reviews(
                raw, soup, "employer" if name == "prepare_employer" else "developer", predicate
            )
            if name == "prepare_freelancer":
                raw["interaction"]["http_steps"].append("portfolio_html_including_css_hidden_items")
        elif name == "prepare_portfolio":
            raw["interaction"]["http_steps"].append("portfolio_html_and_embedded_json")
        else:
            self._issue(raw, "unsupported_http_prepare")
            raw["interaction"]["unresolved"].append("unknown_prepare_callback")

    def _reviews(self, raw, soup, role, predicate):
        configs = []
        try:
            for node in soup.select('[data-vue-component="ReviewsApp"][data-props]'):
                value = json.loads(node["data-props"])
                if value not in configs:
                    configs.append(value)
        except (ValueError, TypeError):
            self._issue(raw, "invalid_review_config")
            return
        if not configs and inferred_empty(soup):
            raw["interaction"]["reviews_inferred_empty"] = True
            return
        if len(configs) != 1 or not isinstance(configs[0], dict):
            self._issue(raw, "missing_or_ambiguous_review_config")
            return
        config = configs[0]
        identity = config.get("profileId")
        if config.get("profileType") != role or type(identity) is not int or identity <= 0:
            self._issue(raw, "review_profile_identity_invalid")
            return
        prefix = re.match(r"^/(ua|ru|en)/", urlsplit(raw["url"]).path)
        prefix = "/" + prefix[1] if prefix else ""
        base = (
            "https://freelancehunt.com"
            + prefix
            + "/profile/dofetchreviews/about/"
            + role
            + "/profile/"
            + str(identity)
        )
        deadline = time.monotonic() + self.max_review_seconds
        page, count, total, seen = 1, 1, None, {}
        owner_key = "employer" if role == "employer" else "freelancer"
        while page <= count:
            if page > self.max_review_pages or time.monotonic() >= deadline:
                self._issue(raw, "review_collection_limit")
                break
            target = base + "?" + urlencode({"page": page})
            if predicate is not None and not predicate(
                SimpleNamespace(url=target, resource_type="xhr")
            ):
                self._issue(raw, "review_request_filtered")
                break
            record = next(
                (r for r in raw["responses"] if r["url"] == target and r["status"] == 200), None
            )
            if record is None:
                try:
                    body, status, effective = self._get(
                        target,
                        domains=("freelancehunt.com",),
                        limit=DOCUMENT_LIMIT,
                        headers={
                            "X-Requested-With": "XMLHttpRequest",
                            "Accept": "application/json",
                        },
                    )
                    record = {
                        "url": effective,
                        "status": status,
                        "content_type": getattr(self.transport, "last_headers", {}).get(
                            "content-type", ""
                        ),
                        "body": body.decode("utf-8-sig"),
                        "body_b64": base64.b64encode(body).decode("ascii"),
                    }
                    raw["responses"].append(record)
                    if _identity(target) != _identity(effective):
                        self._issue(raw, "review_response_identity_changed")
                        break
                except (HTTPFailure, BlockedError) as error:
                    if isinstance(error, HTTPFailure) and error.body is not None:
                        raw["responses"].append(
                            {
                                "url": target,
                                "status": error.status_code,
                                "content_type": getattr(self.transport, "last_headers", {}).get(
                                    "content-type", ""
                                ),
                                "body": error.body.decode("utf-8", "replace"),
                                "body_b64": base64.b64encode(error.body).decode("ascii"),
                            }
                        )
                    self._issue(raw, "review_http_failed")
                    break
                except Exception as error:
                    if isinstance(error, RuntimeError) and str(error) in (
                        "hub_lease_expired",
                        "http_session_lease_changed",
                    ):
                        raise
                    self._issue(raw, "review_request_failed")
                    break
            try:
                value = json.loads(record["body"])
            except (ValueError, TypeError):
                self._issue(raw, "review_response_not_json")
                break
            if not valid_reviews(value):
                self._issue(raw, "review_response_invalid")
                break
            if len(value["items"]) > self.max_review_items:
                self._issue(raw, "review_collection_limit")
                break
            if total is None:
                total, count = value["totalItemCount"], max(1, value["pageCount"])
                if total > self.max_review_items or count > self.max_review_pages:
                    self._issue(raw, "review_collection_limit")
                    break
            elif (value["totalItemCount"], max(1, value["pageCount"])) != (total, count):
                self._issue(raw, "reviews_changed_during_collection")
                break
            invalid = False
            for item in value["items"]:
                if (
                    not isinstance(item, dict)
                    or type(item.get("reviewId")) is not int
                    or item["reviewId"] <= 0
                    or not isinstance(item.get(owner_key), dict)
                    or item[owner_key].get("id") != identity
                ):
                    self._issue(raw, "review_item_identity_invalid")
                    invalid = True
                    break
                if item["reviewId"] in seen:
                    self._issue(raw, "review_pages_overlap")
                    invalid = True
                    break
                seen[item["reviewId"]] = item
            if invalid:
                break
            page += 1
        if total is not None and (len(seen) != total or page <= count):
            self._issue(raw, "review_collection_incomplete")
        raw["interaction"]["http_steps"].append(
            {"reviews": role, "pages": page - 1, "collected": len(seen), "advertised": total}
        )

    def _dynamic(self, raw, soup):
        content = (
            soup.select_one('main article[itemtype*="CreativeWork"] > .widgets')
            or soup.select_one("main")
            or soup
        )
        for node in content.select("video, audio, iframe, object, embed, img[data-src]"):
            value = node.get("src") or node.get("data") or node.get("data-src")
            reason = None
            if value and urlsplit(value).scheme in ("blob", "javascript"):
                reason = "dynamic_media_source_unresolved"
            elif node.name == "img" and node.get("data-src") and not node.get("src"):
                reason = "lazy_media_source_unresolved"
            elif node.name in ("iframe", "object", "embed") and not value:
                reason = "embedded_media_source_unresolved"
            if reason:
                self._issue(raw, reason)
                if reason not in raw["interaction"]["unresolved"]:
                    raw["interaction"]["unresolved"].append(reason)

    def file(self, asset, limit):
        if type(limit) is not int or not 1 <= limit <= FILE_LIMIT or not isinstance(asset, dict):
            raise ValueError("invalid_http_file_request")
        if asset.get("provider") == "youtube":
            self._lifetime(200)
            route = getattr(self.transport, "route", None)
            if not route:
                raise ValueError("http_file_session_not_open")
            reader = self.youtube_reader
            if reader is None:
                from .shot_spec.youtube import obtain_youtube

                reader = obtain_youtube
            return reader(asset["url"], proxy=proxy_options(route), max_bytes=limit)
        address = asset.get("url")
        try:
            body, status, effective = self._get(
                address, domains=("content.freelancehunt.com",), limit=limit
            )
        except (TypeError, ParseError):
            raise IncompleteFile(
                "http_file_source_unresolved", {"reason": "unsupported_file_source"}
            ) from None
        headers = {
            str(k).lower(): str(v)
            for k, v in getattr(self.transport, "last_headers", {}).items()
            if str(k).lower()
            in (
                "content-type",
                "content-length",
                "content-encoding",
                "content-disposition",
                "content-range",
            )
        }
        mime = headers.get("content-type", "").split(";", 1)[0].lower()
        if (
            not body
            or mime in ("text/html", "application/xhtml+xml", "application/json")
            or body.lstrip().lower().startswith((b"<!doctype html", b"<html"))
        ):
            raise IncompleteFile("http_file_body_invalid")
        if status == 206:
            match = re.fullmatch(r"bytes 0-(\d+)/(\d+)", headers.get("content-range", ""))
            if not match or int(match[1]) + 1 != int(match[2]) or len(body) != int(match[2]):
                raise IncompleteFile("http_partial_file_response")
            status = 200
        return {"body": body, "status": status, "headers": headers, "method": "http_same_lease"}


@contextmanager
def fetch_session(*, transport=None, provider="auto", **options):
    """Yield the old fetch seam; close its one transport when this worker ends."""
    owner = (
        transport
        if transport is not None
        else HubTransport(DOMAINS, provider=provider, use_session=True)
    )
    try:
        yield HttpFetch(owner, **options)
    finally:
        owner.close()
