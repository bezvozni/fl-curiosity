"""Extract observed seller portfolio previews without inventing project resources."""

from copy import deepcopy
import json
import re
from urllib.parse import urlsplit

from ...model import Page, ParseError, Record, Request

INDEX_ROUTE = "/portfolio/api/sellers/:username/portfolio"
_API_PATH = re.compile(
    r"/portfolio/api/sellers/([A-Za-z0-9][A-Za-z0-9_-]*)/portfolio"
    r"(?:/([A-Za-z0-9][A-Za-z0-9_-]*))?"
)
_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


def _object(value, name):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("invalid_" + name)
    return value


def _list(value, name):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("invalid_" + name)
    return value


def _sections(payload):
    if not isinstance(payload, dict):
        raise ValueError("invalid_portfolio_payload")
    portfolio = _object(payload.get("portfolio"), "portfolio")
    seller = _object(payload.get("seller"), "portfolio_seller")
    portfolios = _object(seller.get("portfolios"), "seller_portfolios")
    return portfolio, seller, portfolios


def _projects(portfolio, portfolios):
    for parent, block in (("portfolio", portfolio), ("seller.portfolios", portfolios)):
        for index, project in enumerate(
            _list(block.get("portfolioProjects"), "portfolio_projects")
        ):
            if not isinstance(project, dict):
                raise ValueError("invalid_portfolio_project")
            project_id = project.get("id")
            if project_id is not None and not (
                isinstance(project_id, str)
                and project_id.strip()
                or type(project_id) is int
                and project_id >= 0
            ):
                raise ValueError("invalid_portfolio_project_id")
            path = f"{parent}.portfolioProjects[{index}]"
            key = "id:" + str(project_id) if project_id is not None else "path:" + path
            yield key, path, project


def portfolio_summary(payload):
    """Separate observed project enumeration from uncollected project contents."""
    portfolio, _, portfolios = _sections(payload)
    counts = {}
    for path, block, key in (
        ("portfolio.projectsCount", portfolio, "projectsCount"),
        ("seller.portfolios.totalCount", portfolios, "totalCount"),
    ):
        value = block.get(key)
        if value is not None:
            if type(value) is not int or value < 0:
                raise ValueError("invalid_portfolio_projects_count")
            counts[path] = value
    remaining = _list(portfolio.get("nextProjectIds"), "portfolio_next_project_ids")
    if any(not isinstance(value, str) or not value.strip() for value in remaining):
        raise ValueError("invalid_portfolio_next_project_id")
    loaded = len({key for key, _, _ in _projects(portfolio, portfolios)})
    count = next(iter(counts.values()), None)
    conflict = len(set(counts.values())) > 1
    enumerated = count is not None and not conflict and loaded == count and not remaining
    return {
        "projects_count": count,
        "observed_projects": loaded,
        "reported_counts": counts,
        "count_conflict": conflict,
        "next_project_ids": deepcopy(remaining),
        "projects_complete": enumerated,
        "complete": enumerated and count == 0,
        "scope": "embedded_project_previews",
    }


def portfolio_media(payload, references):
    """Use the parser's reference traversal for every observed media URL.

    Project previews can appear twice with different CDN transformations. Keep
    both exact source paths and native records under their shared project ID.
    Thumbnail arrays have no project identity and remain explicitly unattributed.
    """
    portfolio, seller, portfolios = _sections(payload)
    portfolio_summary(payload)
    result = []
    projects = {}
    for key, path, project in _projects(portfolio, portfolios):
        if key not in projects:
            projects[key] = {
                "position": len(projects) + 1,
                "scope": "seller_portfolio",
                "kind": "project_preview",
                "identity_path": "seller_portfolio." + key,
                "source": {"project_id": project.get("id"), "appearances": []},
                "references": [],
            }
            result.append(projects[key])
        target = projects[key]
        target["source"]["appearances"].append({"source_path": path, "project": deepcopy(project)})
        item = project.get("item")
        if item is not None and not isinstance(item, str):
            raise ValueError("invalid_portfolio_project_item")
        target["references"].extend(references(item, path + ".item", True))

    def add_media(value, path, scope, kind, source):
        if value is not None and not isinstance(value, str):
            raise ValueError("invalid_portfolio_media_url")
        refs = references(value, path, True)
        if refs:
            result.append(
                {
                    "position": len(result) + 1,
                    "scope": scope,
                    "kind": kind,
                    "identity_path": path,
                    "source": deepcopy(source),
                    "references": refs,
                }
            )

    for index, thumbnail in enumerate(
        _list(portfolio.get("portfolioProjectsThumbs"), "portfolio_project_thumbnails")
    ):
        if not isinstance(thumbnail, dict):
            raise ValueError("invalid_portfolio_project_thumbnail")
        add_media(
            thumbnail.get("photo_url"),
            f"portfolio.portfolioProjectsThumbs[{index}].photo_url",
            "seller_portfolio_preview",
            "image",
            thumbnail,
        )
    intro = _object(seller.get("introVideo"), "seller_intro_video")
    add_media(intro.get("url"), "seller.introVideo.url", "seller_intro_video", "video", intro)
    user = _object(seller.get("user"), "portfolio_seller_user")
    image = _object(user.get("profileImage"), "seller_profile_image")
    preview = _object(image.get("previewUrl"), "seller_profile_image_preview")
    add_media(
        preview.get("url"),
        "seller.user.profileImage.previewUrl.url",
        "seller_avatar",
        "image",
        image,
    )
    return result


def _component(value, field):
    if not isinstance(value, str) or _COMPONENT.fullmatch(value) is None:
        raise ParseError("invalid_portfolio_" + field)
    return value


def _api_parts(url):
    try:
        parts = urlsplit(url)
        matched = _API_PATH.fullmatch(parts.path)
        if (
            parts.scheme != "https"
            or parts.netloc not in ("www.fiverr.com", "fiverr.com")
            or parts.query
            or parts.fragment
            or matched is None
        ):
            raise ParseError("invalid_portfolio_api_url")
    except (TypeError, ValueError) as exc:
        raise ParseError("invalid_portfolio_api_url") from exc
    username, project_id = matched.groups()
    base = "https://" + parts.netloc + INDEX_ROUTE.replace(":username", username)
    return username, project_id, base


def portfolio_requests(payload, soup):
    """Follow only the native read-only portfolio route from this captured HTML."""
    portfolio, seller, _ = _sections(payload)
    if soup is None:
        return []
    script = soup.find("script", id="layout-routes")
    if script is None:
        return []
    try:
        routes = json.loads(script.get_text())
    except (TypeError, json.JSONDecodeError) as exc:
        raise ParseError("invalid_portfolio_layout_routes") from exc
    if not isinstance(routes, dict):
        raise ParseError("invalid_portfolio_layout_routes")
    route = routes.get("portfolio_page_seller_portfolio_data")
    if route is None:
        return []
    if route != INDEX_ROUTE:
        raise ParseError("unsupported_portfolio_index_route")
    user = _object(seller.get("user"), "portfolio_seller_user")
    names = [value for value in (portfolio.get("username"), user.get("name")) if value is not None]
    if not names:
        return []
    for name in names:
        _component(name, "username")
    if len(set(names)) != 1:
        raise ParseError("portfolio_seller_identity_mismatch")
    return [Request("https://www.fiverr.com" + route.replace(":username", names[0]), "detail")]


def _api_object(value, field):
    if not isinstance(value, dict):
        raise ParseError("invalid_portfolio_api_" + field)
    return value


def _api_count(value, field):
    if type(value) is not int or value < 0:
        raise ParseError("invalid_portfolio_api_" + field)
    return value


def _api_project(project, references, *, full):
    _api_object(project, "project")
    project_id = _component(project.get("id"), "project_id")
    if project.get("title") is not None and not isinstance(project["title"], str):
        raise ParseError("invalid_portfolio_api_project_title")
    if project.get("source") is not None and not isinstance(project["source"], str):
        raise ParseError("invalid_portfolio_api_project_source")
    items = _api_object(project.get("items"), "items")
    nodes = items.get("nodes")
    if not isinstance(nodes, list):
        raise ParseError("invalid_portfolio_api_nodes")
    count = items.get("totalCount")
    if full or count is not None:
        count = _api_count(count, "item_count")
        if len(nodes) > count:
            raise ParseError("portfolio_api_item_count_mismatch")
    refs = []
    node_ids = set()
    for index, node in enumerate(nodes):
        _api_object(node, "node")
        node_id = node.get("id")
        if node_id is not None:
            _component(node_id, "item_id")
            if node_id in node_ids:
                raise ParseError("duplicate_portfolio_api_item")
            node_ids.add(node_id)
        attachment = node.get("attachment")
        if attachment is None:
            continue
        _api_object(attachment, "attachment")
        if attachment.get("contentType") is not None and not isinstance(
            attachment["contentType"], str
        ):
            raise ParseError("invalid_portfolio_api_content_type")
        for key in ("previewUrl", "mediaUrl", "pdfOpenUrl"):
            value = attachment.get(key)
            if value is not None and not isinstance(value, str):
                raise ParseError("invalid_portfolio_api_media_url")
            for ref in references(value, f"items.nodes[{index}].attachment.{key}", True):
                refs.append(
                    {
                        **ref,
                        "scope": "seller_portfolio" if full else "seller_portfolio_preview",
                        "project_id": project_id,
                        "item_index": index,
                        "item_id": node_id,
                        "downloaded": False,
                    }
                )
    return project_id, nodes, count, refs


def _project_record(project, username, base, references, capture_source_path=""):
    project_id, nodes, total, refs = _api_project(project, references, full=True)
    description = project.get("description")
    if description is not None and not isinstance(description, str):
        raise ParseError("invalid_portfolio_api_description")
    native_title = project.get("title")
    title = (
        native_title if native_title and native_title.strip() else "Portfolio project " + project_id
    )
    return Record(
        username + ":" + project_id,
        "portfolio_project",
        title,
        base + "/" + project_id,
        description or "",
        data={
            "username": username,
            "scope": "seller_portfolio_project",
            "source": deepcopy(project),
            "capture_source_path": capture_source_path,
            "media_references": refs,
            "items_observed": len(nodes),
            "items_total": total,
            "content_complete": len(nodes) == total,
            "all_original_media": False,
        },
    )


def parse_api(body, url, references):
    """Parse observed portfolio API routes, preserving native response fields."""
    username, expected_id, base = _api_parts(url)
    try:
        source = json.loads(body)
    except (TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ParseError("fiverr_portfolio_json_invalid") from exc
    _api_object(source, "response")
    try:
        if expected_id is not None:
            project = _project_record(source, username, base, references)
            if source["id"] != expected_id:
                raise ParseError("portfolio_api_project_identity_mismatch")
            return Page([project], [], complete=project.data["content_complete"])
        projects = source.get("projects")
        if not isinstance(projects, list) or "firstProject" not in source:
            raise ParseError("invalid_portfolio_api_index")
        total = _api_count(source.get("totalProjects"), "project_count")
        if len(projects) > total:
            raise ParseError("portfolio_api_project_count_mismatch")
        seen = set()
        preview_refs = []
        for index, project in enumerate(projects):
            project_id, _, _, refs = _api_project(project, references, full=False)
            if project_id in seen:
                raise ParseError("duplicate_portfolio_api_project")
            seen.add(project_id)
            preview_refs.extend(
                {**ref, "capture_source_path": f"projects[{index}]"} for ref in refs
            )
        records = []
        first = source["firstProject"]
        first_id = None
        first_complete = False
        if first is not None:
            full = _project_record(first, username, base, references, "firstProject")
            first_id = first["id"]
            if first_id not in seen:
                raise ParseError("portfolio_api_first_project_identity_mismatch")
            first_complete = full.data["content_complete"]
            records.append(full)
        complete = len(projects) == total
        index = Record(
            username,
            "seller_portfolio",
            username + " portfolio",
            base,
            data={
                "username": username,
                "scope": "seller_portfolio_index",
                "source": deepcopy(source),
                "media_references": preview_refs,
                "projects_observed": len(projects),
                "projects_total": total,
                "all_projects": complete,
                "content_complete": complete and total == 0,
            },
        )
        followups = [
            Request(base + "/" + project["id"], "detail")
            for project in projects
            if project["id"] != first_id or not first_complete
        ]
        return Page([index, *records], followups, complete=complete)
    except ParseError:
        raise
    except ValueError as exc:
        raise ParseError(str(exc)) from exc
