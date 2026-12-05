"""One page = fetch it, hand the raw shot to on_raw, parse it; project and showcase files are downloaded too."""

from .internals.diagnostics import observe_shot
from .fetch.employer import fetch_employer
from .internals.files import download_files
from .fetch.freelancer import fetch_freelancer
from .fetch.project import fetch_project
from .fetch.showcase import fetch_showcase
from .parsing.employer import parse_employer
from .parsing.freelancer import parse_freelancer
from .parsing.project import parse_project, parse_project_files
from .parsing.showcase import parse_showcase
from .urls import SHOWCASE_URL, employer_url, freelancer_url, project_url


@observe_shot
def shot_project(url, *, fetch, on_raw=None):
    url, project_id = project_url(url)
    if not callable(fetch) or (on_raw is not None and not callable(on_raw)):
        raise TypeError("Expected callable browser opener and optional raw callback")
    raw = fetch_project(url, fetch=fetch)
    if on_raw is not None:
        on_raw(raw)
    if project_url(raw["url"])[1] != project_id:
        raise RuntimeError("Redirected to another project")
    project = parse_project(raw)
    files = parse_project_files(raw)
    if files["files"] and not callable(getattr(fetch, "file", None)):
        raise TypeError("fetch.file is required for project attachments")
    project["attachment"] = download_files(files, read_file=getattr(fetch, "file", None))
    return project


@observe_shot
def shot_employer(url, *, fetch, on_raw=None):
    url, username = employer_url(url)
    if not callable(fetch) or on_raw is not None and not callable(on_raw):
        raise TypeError("Expected callable browser and optional raw callback")
    raw = fetch_employer(url, fetch=fetch)
    if on_raw is not None:
        on_raw(raw)
    if employer_url(raw["url"])[1] != username:
        raise RuntimeError("Redirected to another employer")
    return parse_employer(raw)


@observe_shot
def shot_freelancer(url, *, fetch, on_raw=None):
    url, username = freelancer_url(url)
    if not callable(fetch) or on_raw is not None and not callable(on_raw):
        raise TypeError("Expected callable browser and optional raw callback")
    raw = fetch_freelancer(url, fetch=fetch)
    if on_raw is not None:
        on_raw(raw)
    if freelancer_url(raw["url"])[1] != username:
        raise RuntimeError("Redirected to another freelancer")
    return parse_freelancer(raw)


@observe_shot
def shot_showcase(url, *, fetch, on_raw=None):
    match = SHOWCASE_URL.fullmatch(url) if isinstance(url, str) else None
    if not match:
        raise ValueError("Expected a Freelancehunt showcase work URL")
    raw = fetch_showcase(url.split("#")[0], fetch=fetch)
    if on_raw:
        on_raw(raw)
    actual = SHOWCASE_URL.fullmatch(raw["url"])
    if not actual or actual[1] != match[1]:
        raise RuntimeError("Portfolio identity changed")
    return parse_showcase(raw)
