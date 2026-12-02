"""Explicit public Upwork telemetry projection; never forward arbitrary URLs or errors."""

import re
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit


def public_page(url):
    result = dict(
        public_url=None,
        object_type=None,
        object_id=None,
        category=None,
        category_filters={},
        keywords=None,
        page_number=None,
        page_size=None,
        sort=None,
    )
    try:
        if not isinstance(url, str) or len(url) > 8192:
            return result
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.hostname not in ("upwork.com", "www.upwork.com")
            or parts.username
            or parts.password
            or parts.port not in (None, 443)
        ):
            return result
        path = parts.path
        category = re.fullmatch(r"/freelance-jobs/([a-z0-9]+(?:-[a-z0-9]+)*)/?", path)
        job = re.fullmatch(r"/(?:jobs|freelance-jobs/apply)/(?:[^/]*_)?(~\d+)/?", path)
        if job and len(job[1]) <= 41:
            path = "/jobs/" + job[1]
            result.update(object_type="job", object_id=job[1])
        elif category and category[1] != "apply" and len(category[1]) <= 120:
            result.update(object_type="category", category=category[1])
        elif path.rstrip("/") == "/freelance-jobs":
            result["object_type"] = "category_directory"
        elif path.rstrip("/") == "/nx/search/jobs":
            result["object_type"] = "job_search"
        else:
            return result
        query = parse_qs(parts.query, keep_blank_values=True, max_num_fields=100)
        selected = {}
        if not job:
            for key, field in (("page", "page_number"), ("per_page", "page_size")):
                values = query.get(key, [])
                if len(values) == 1 and re.fullmatch(r"\d{1,6}", values[0]):
                    selected[key] = values[0]
                    result[field] = int(values[0])
            values = query.get("sort", [])
            if len(values) == 1 and values[0] in ("recency", "relevance", "newest"):
                selected["sort"] = result["sort"] = values[0]
            if result["object_type"] == "job_search":
                values = query.get("q", [])
                if (
                    len(values) == 1
                    and len(values[0]) <= 200
                    and all(character.isprintable() for character in values[0])
                    and not re.search(
                        r"https?://|[\w.-]+@|(?:token|password|key|secret)\s*[:=]", values[0], re.I
                    )
                ):
                    selected["q"] = result["keywords"] = values[0]
                for key in ("category2", "category2_uid", "subcategory2_uid"):
                    values = query.get(key, [])
                    if len(values) == 1 and re.fullmatch(r"\d{1,30}(?:,\d{1,30}){0,5}", values[0]):
                        selected[key] = result["category"] = values[0]
                        result["category_filters"][key] = values[0]
        result["public_url"] = urlunsplit(
            ("https", "www.upwork.com", path, urlencode(selected), "")
        )
    except (TypeError, ValueError):
        pass
    return result


def saved_records(page):
    """Bounded public identities, only after the owning saver has committed."""
    records = []
    for record in page.records[:10]:
        context = public_page(record.url)
        if context["object_type"] == "job":
            records.append(dict(id=context["object_id"], public_url=context["public_url"]))
    return records


HTTP_REASONS = {
    "Browser challenge": "browser_challenge",
    "Not enough lease lifetime for solver": "solver_lease_too_short",
    "External endpoint required for solver": "solver_external_endpoint_missing",
    "Cannot verify solver route IP": "solver_ip_unverified",
    "Solver route IP changed": "solver_ip_changed",
    "Request exceeded total time limit": "request_timeout",
    "Response exceeded total time limit": "response_timeout",
    "Response exceeds byte limit": "response_too_large",
    "Redirect has no Location": "redirect_location_missing",
    "Too many redirects": "redirect_limit",
    "Solver failed: SolverUnsettled": "solver_unsettled",
    "Upwork route cooling down": "upwork_route_cooling_down",
    "Upwork Cloudflare route blocked": "upwork_cloudflare_route_blocked",
    "upwork_job_private_listing": "upwork_job_private_listing",
    "Solver route network failure": "solver_route_network_failure",
}
for code in (
    "ERROR_CAPTCHA_UNSOLVABLE",
    "ERROR_NO_SLOT_AVAILABLE",
    "ERROR_ZERO_BALANCE",
    "ERROR_KEY_DOES_NOT_EXIST",
    "ERROR_PROXY_CONNECTION_FAILED",
):
    HTTP_REASONS["Solver failed: SolverError: " + code] = code


def safe_reason(error):
    # Exact public contract identifiers only; arbitrary exception text is never emitted.
    from ..model import BlockedError, ParseError
    from ..transport import HTTPFailure, HubLeaseUnavailable

    if isinstance(error, HubLeaseUnavailable):
        return "hub_lease_temporarily_unavailable"

    if isinstance(error, HTTPFailure):
        if str(error) in HTTP_REASONS:
            return HTTP_REASONS[str(error)]
        status = error.status_code
        if type(status) is int and 100 <= status <= 599:
            return "http_" + str(status)
        return "http_failure"
    if isinstance(error, ParseError):
        if str(error) in PARSE_REASONS:
            return str(error)
        return "page_blocked" if isinstance(error, BlockedError) else "page_contract_failed"
    return "request_or_task_failed"


PARSE_REASONS = frozenset(
    {
        "upwork_browser_challenge",
        "upwork_listing_contract_missing",
        "upwork_public_category_scope_missing",
        "upwork_category_identity_mismatch",
        "upwork_nuxt_data_missing",
        "upwork_nuxt_jobs_invalid",
        "upwork_saved_cards_empty",
        "upwork_invalid_saved_json",
        "upwork_unrecognized_saved_json",
        "upwork_project_detail_missing",
        "upwork_job_no_longer_available",
        "upwork_job_private_listing",
        "upwork_project_identity_mismatch",
        "upwork_server_timestamp_invalid",
        "upwork_server_detail_invalid",
        "upwork_server_detail_identity_mismatch",
        "upwork_server_search_invalid",
        "upwork_server_search_identity_mismatch",
        "upwork_server_search_paging_invalid",
        "upwork_server_search_job_invalid",
        "upwork_server_search_visible_mismatch",
        "upwork_server_taxonomy_invalid",
        "upwork_saved_detail_invalid",
        "upwork_nuxt_visible_identity_mismatch",
        "upwork_nuxt_job_fields_missing",
        "upwork_nuxt_job_identity_mismatch",
        "upwork_nuxt_category_identity_mismatch",
        "upwork_nuxt_category_ambiguous",
        "upwork_nuxt_skill_mismatch",
        "upwork_nuxt_job_invalid",
        "upwork_nuxt_job_url_invalid",
        "upwork_directory_contract_missing",
        "upwork_directory_categories_missing",
        "upwork_active_pagination_requires_browser",
        "upwork_pagination_target_invalid",
        "upwork_pagination_not_next",
        "upwork_pagination_query_changed",
        "upwork_card_title_missing",
        "invalid_upwork_category_url",
        "invalid_upwork_job_url",
        "invalid_upwork_category_slug",
    }
)
