"""Optional shot-result callback without importing historical solver packages."""

from functools import wraps
from urllib.parse import urlsplit, urlunsplit


def safe_url(url):
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.hostname or "", parts.path, "", ""))


def observe_shot(function):
    @wraps(function)
    def observed(*args, **kwargs):
        result = function(*args, **kwargs)
        callback = getattr(kwargs.get("fetch"), "on_shot", None)
        if callback:
            callback(function.__name__, result)
        return result

    return observed
