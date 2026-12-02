"""Requests-shaped access through an owned Hub lease; no direct fallback."""

from urllib.parse import urlsplit

from requests import Response

from .transport import HTTPFailure, HubTransport


def proxy_options(route):
    parts = urlsplit(route["local_proxy_url"])
    if (
        parts.scheme != "http"
        or parts.hostname != "127.0.0.1"
        or not parts.username
        or not parts.password
    ):
        raise ValueError("invalid_hub_proxy")
    from urllib.parse import unquote

    return {
        "server": f"http://127.0.0.1:{parts.port}",
        "username": unquote(parts.username),
        "password": unquote(parts.password),
    }


def get(
    url,
    *,
    domains,
    provider="auto",
    timeout=35,
    max_bytes=16 * 1024 * 1024,
    maintenance_wait_seconds=600,
    hub=None,
    **options,
):
    """Return a buffered response compatible with recovered stage interfaces."""
    with HubTransport(
        domains, provider=provider, timeout=timeout, max_body_bytes=max_bytes, hub=hub
    ) as transport:
        transport.maintenance_wait_seconds = maintenance_wait_seconds
        failure = None
        try:
            body, status, effective = transport.get(url)
        except HTTPFailure as error:
            if error.body is None:
                raise
            body, status, effective = error.body, error.status_code, url
            failure = {
                "type": "HTTPFailure",
                "status_code": status,
                "blocked": error.blocked,
                "permanent": error.permanent,
            }
        headers = transport.last_headers
    response = Response()
    response._content = body
    response._content_consumed = True
    response.status_code = status
    response.url = effective
    response.encoding = "utf-8"
    response.headers.update(headers)
    response.parser_failure = failure
    return response
