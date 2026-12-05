"""Request a project page; the raw shot is parsed by parsing.project."""

from urllib.parse import urlsplit

from ..urls import project_url


def fetch_project(url, *, fetch):
    url, _ = project_url(url)
    return fetch(
        url,
        ready="h1.assignment-title",
        select_request=lambda request: urlsplit(request.url).hostname == "freelancehunt.com"
        and not urlsplit(request.url).path.startswith("/cdn-cgi/"),
    )
