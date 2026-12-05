"""Every Freelancehunt address in one place: URL patterns, ids and logins taken from URLs.

No network, no database: other layers import these helpers instead of their own regexes."""

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.parse import parse_qs

PROJECT_URL = re.compile(
    r"(?P<url>https://freelancehunt\.com/(?:ua/|en/|ru/)?project/[^/?#\s]+/(?P<id>[1-9]\d*)\.html)(?:[?#][^\s]*)?"
)


def project_url(url):
    match = PROJECT_URL.fullmatch(url) if isinstance(url, str) else None
    if match is None:
        raise ValueError("Expected an HTTPS Freelancehunt project URL")
    return match["url"], int(match["id"])


EMPLOYER_URL = re.compile(
    r"(?P<url>https://freelancehunt\.com/(?:ua/|en/|ru/)?employer/(?P<name>[^/?#\s]+)\.html)(?:[?#][^\s]*)?"
)


def employer_url(url):
    match = EMPLOYER_URL.fullmatch(url) if isinstance(url, str) else None
    if match is None:
        raise ValueError("Expected an HTTPS Freelancehunt employer URL")
    return match["url"], match["name"]


FREELANCER_URL = re.compile(
    r"(?P<url>https://freelancehunt\.com/(?:ua/|en/|ru/)?freelancer/(?P<name>[^/?#\s]+)\.html)(?:[?#][^\s]*)?"
)


def freelancer_url(url):
    match = FREELANCER_URL.fullmatch(url) if isinstance(url, str) else None
    if match is None:
        raise ValueError("Expected an HTTPS Freelancehunt freelancer URL")
    return match["url"], match["name"]


# Any employer or freelancer profile; role says which of the two.
PROFILE_URL = re.compile(
    r"https://freelancehunt\.com/(?:ua/|en/|ru/)?(?P<role>employer|freelancer)/[^/?#\s]+\.html"
)


SHOWCASE_URL = re.compile(
    r"https://freelancehunt\.com/(?:ua/|en/|ru/)?showcase/work/[^/?#\s]+/([1-9]\d*)\.html(?:[?#][^\s]*)?"
)


def profile_url(url, role):
    parsed = urlsplit(url)
    parts = parsed.path.strip("/").split("/")
    if parts[0] in ("ua", "ru", "en"):
        parts = parts[1:]
    if (
        parsed.scheme != "https"
        or parsed.netloc != "freelancehunt.com"
        or len(parts) != 2
        or parts[0] != role
        or not parts[1].endswith(".html")
    ):
        raise ValueError("Invalid profile URL")
    return urlunsplit(("https", parsed.netloc, "/" + "/".join(parts), "", ""))


def login(url, role):
    """The login of a profile URL; the language prefix is not part of it."""
    parts = urlsplit(url).path.strip("/").split("/")
    if parts and parts[0] in ("ua", "ru", "en"):
        parts = parts[1:]
    if (
        urlsplit(url).scheme != "https"
        or urlsplit(url).hostname != "freelancehunt.com"
        or len(parts) != 2
        or parts[0] != role
        or not parts[1].endswith(".html")
        or len(parts[1]) <= len(".html")
    ):
        raise ValueError("Invalid profile URL")
    return parts[1][: -len(".html")]


def profile(login_name, role):
    return f"https://freelancehunt.com/{role}/{login_name}.html"


def public_url(url):
    parts = urlsplit(url)
    if (
        parts.scheme == "https"
        and parts.netloc == "api.freelancehunt.com"
        and parts.path == "/v2/projects"
    ):
        query = [
            (key, value)
            for key, value in parse_qsl(parts.query)
            if key in ("page[size]", "page[number]") and value.isdigit()
        ]
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))
    try:
        return entity(url)[2]
    except ValueError:
        return None


def entity(url):
    parts = urlsplit(url)
    clean = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    for language in ("ua", "ru", "en"):
        clean = clean.replace("freelancehunt.com/" + language + "/", "freelancehunt.com/", 1)
    if "/project/" in clean:
        canonical, identity = project_url(clean)
        return "project", str(identity), canonical
    if "/employer/" in clean:
        _, identity = employer_url(clean)
        return "employer", identity, profile_url(clean, "employer")
    if "/freelancer/" in clean:
        _, identity = freelancer_url(clean)
        return "freelancer", identity, profile_url(clean, "freelancer")
    match = SHOWCASE_URL.fullmatch(clean)
    if match:
        return "showcase", match[1], clean
    raise ValueError("unsupported_freelancehunt_entity")


def youtube_url(url):
    target = urlsplit(url)
    if target.scheme not in ("http", "https") or target.username or target.password:
        return None
    host = target.hostname
    if host == "youtu.be":
        identity = target.path.strip("/")
    elif host in (
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "youtube-nocookie.com",
        "www.youtube-nocookie.com",
    ):
        identity = (
            parse_qs(target.query).get("v", [""])[0]
            if target.path == "/watch"
            else (
                target.path.rsplit("/", 1)[-1]
                if target.path.startswith(("/embed/", "/shorts/", "/live/"))
                else ""
            )
        )
    else:
        return None
    return (
        "https://www.youtube.com/watch?v=" + identity
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", identity)
        else None
    )
