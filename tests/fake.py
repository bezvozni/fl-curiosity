"""Test doubles of a site adapter: get(url) -> gateway.Response, without network."""

from fl_curiosity.gateway import Response


def site(source):
    """get(url) over a fake whose .get(url) (or itself) returns (body, status, url) or Response."""
    call = source.get if hasattr(source, "get") else source

    def get(url):
        result = call(url)
        if isinstance(result, Response):
            return result
        body, status, effective = result
        return Response(status=status, url=effective, body=body)

    return get


def response(body=b"", status=200, url="https://example.invalid/", headers=None):
    return Response(status=status, url=url, body=body, headers=dict(headers or {}))
