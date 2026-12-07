"""Identity-checked projections of observed server state, without executing JS."""

from datetime import datetime
import re
from urllib.parse import parse_qs, urlsplit

from ..model import ParseError, Record
from .nuxt import decode


def state(soup):
    script = soup.find("script", id="__NUXT_DATA__", type="application/json")
    return decode(script.get_text()) if script is not None else None


def timestamp(value):
    if value is None:
        return None
    try:
        valid = (
            isinstance(value, str) and datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo
        )
    except ValueError:
        valid = False
    if not valid:
        raise ParseError("upwork_server_timestamp_invalid")
    return value


def detail(soup, identity):
    root = state(soup)
    if root is None:
        return None
    payload = root.get("vuex", {}).get("jobDetails")
    if payload is None:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("job"), dict):
        raise ParseError("upwork_server_detail_invalid")
    if payload["job"].get("ciphertext") != identity:
        raise ParseError("upwork_server_detail_identity_mismatch")
    # No visitor/auth/session/tracking state. All returned values come from the
    # job response; empty history/applicants is not evidence of a complete list.
    result = {
        key: payload[key]
        for key in (
            "job",
            "buyer",
            "openJobs",
            "similarJobs",
            "workHistory",
            "applicants",
            "sands",
            "enterpriseJobAdditionalInfo",
            "teamUid",
            "isPhoneVerified",
            "clientSignals",
        )
        if key in payload
    }
    result["availability"] = {
        "history_complete": False,
        "applicant_identities_complete": False,
        "attachments_downloaded": False,
        "unresolved": ["server_snapshot_only", "no_authenticated_expansion"],
    }
    for field in ("postedOn", "publishTime", "createdOn"):
        timestamp(payload["job"].get(field))
    return result


class PastEnd(Exception):
    """A search page beyond the site's own total: no jobs, and the honest end of the results.

    Upwork answers such a page with jobs [] while paging.count still echoes the page size; the
    total shrinks while a crawl goes on, so a queued page can land there.
    """


def search(soup, url, visible):
    from .parser import job_link

    root = state(soup)
    if root is None:
        return visible
    payload = root.get("vuex", {}).get("jobsSearch")
    if payload is None:
        return visible
    if not isinstance(payload, dict) or not isinstance(payload.get("jobs"), list):
        raise ParseError("upwork_server_search_invalid")
    query = parse_qs(urlsplit(url).query)
    echoed = payload.get("searchQueryCache")
    if not isinstance(echoed, dict):
        raise ParseError("upwork_server_search_identity_mismatch")
    for name, values in query.items():
        if len(values) != 1 or str(echoed.get(name, "")) != values[0]:
            raise ParseError("upwork_server_search_identity_mismatch")
    if any(
        name not in query and str(value) not in ("", "1" if name == "page" else "")
        for name, value in echoed.items()
    ):
        raise ParseError("upwork_server_search_identity_mismatch")
    paging = payload.get("paging")
    if not isinstance(paging, dict) or any(
        type(paging.get(k)) is not int or paging[k] < 0 for k in ("total", "offset", "count")
    ):
        raise ParseError("upwork_server_search_paging_invalid")
    per_page = root.get("vuex", {}).get("jobsSearch", {}).get("jobsPerPage")
    page_number = int(query.get("page", ["1"])[0])
    if (
        type(per_page) is not int
        or per_page < 1
        or paging["offset"] != (page_number - 1) * per_page
    ):
        raise ParseError("upwork_server_search_paging_invalid")
    if not payload["jobs"] and not visible and paging["offset"] >= paging["total"]:
        raise PastEnd()
    records = {r.id: r for r in visible}
    ordered = []
    seen = set()
    for native in payload["jobs"]:
        if not isinstance(native, dict) or not re.fullmatch(r"~\d+", native.get("ciphertext", "")):
            raise ParseError("upwork_server_search_job_invalid")
        identity, address = job_link("/jobs/" + native["ciphertext"])
        if (
            identity in seen
            or not isinstance(native.get("title"), str)
            or not isinstance(native.get("description"), str)
        ):
            raise ParseError("upwork_server_search_job_invalid")
        seen.add(identity)
        record = records.get(identity) or Record(
            identity, "job", native["title"], address, native["description"]
        )
        record.data.update(
            server_source=native, source_format="nuxt_search+html", detail_complete=False
        )
        record.published_at = timestamp(native.get("publishedOn"))
        ordered.append(record)
    if set(records) - seen:
        raise ParseError("upwork_server_search_visible_mismatch")
    # paging.count echoes the page size; the last page holds only what is left of the total.
    if len(ordered) != min(paging["count"], max(paging["total"] - paging["offset"], 0)):
        raise ParseError("upwork_server_search_paging_invalid")
    filters = root.get("vuex", {}).get("jobsFilters", {}).get("filters", {})
    taxonomy = filters.get("categories")
    categories = []
    if taxonomy is not None:
        if not isinstance(taxonomy, list):
            raise ParseError("upwork_server_taxonomy_invalid")
        for group in taxonomy:
            if (
                not isinstance(group, dict)
                or group.get("urlName") != "category2_uid"
                or not re.fullmatch(r"\d{1,30}", str(group.get("value", "")))
            ):
                raise ParseError("upwork_server_taxonomy_invalid")
            children = []
            for child in group.get("subcategories", []):
                if child.get("urlName") != "subcategory2_uid" or not re.fullmatch(
                    r"\d{1,30}", str(child.get("value", ""))
                ):
                    raise ParseError("upwork_server_taxonomy_invalid")
                children.append(dict(value=str(child["value"]), label=child.get("label")))
            categories.append(
                dict(value=str(group["value"]), label=group.get("label"), children=children)
            )
    if ordered:
        options = {}
        for name, field in (("jobType", "t"), ("contractorTier", "contractor_tier")):
            facet = filters.get(name, {})
            if facet.get("name") == field:
                values = [str(option["value"]) for option in facet.get("options", [])]
                if not all(re.fullmatch(r"\d{1,2}", value) for value in values):
                    raise ParseError("upwork_server_taxonomy_invalid")
                options[field] = values
        ordered[0].data["search_page"] = dict(
            paging=paging, per_page=per_page, categories=categories, split_options=options
        )
    return ordered
