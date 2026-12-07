"""Every Freelancehunt address in one place: URL patterns, ids and logins taken from URLs.

No network, no database: kinds and the collector import these helpers instead of their own
regexes. Pages are queued under their canonical URL: https, no language prefix, no query.
"""

import re
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

SITE = "https://freelancehunt.com"
API = "https://api.freelancehunt.com/v2"
FEED = API + "/projects?page%5Bsize%5D=50"
LANGUAGE = r"(?:ua/|en/|ru/)?"
PROJECT_URL = re.compile(
    r"https://freelancehunt\.com/"
    + LANGUAGE
    + r"project/(?P<slug>[^/?#\s]+)/(?P<id>[1-9]\d*)\.html"
)
PROFILE_URL = re.compile(
    r"https://freelancehunt\.com/"
    + LANGUAGE
    + r"(?P<role>employer|freelancer)/(?P<login>[^/?#\s]+)\.html"
)
WORK_URL = re.compile(
    r"https://freelancehunt\.com/"
    + LANGUAGE
    + r"showcase/work/(?P<slug>[^/?#\s]+)/(?P<id>[1-9]\d*)\.html"
)
REVIEWS_URL = re.compile(
    r"https://freelancehunt\.com/"
    + LANGUAGE
    + r"profile/dofetchreviews/about/(?P<role>employer|developer)/profile/(?P<id>[1-9]\d*)"
)
FEED_PATH = "/v2/projects"


def bare(url):
    """The URL without query and fragment."""
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def without_language(url):
    return re.sub(r"^https://freelancehunt\.com/(?:ua|en|ru)/", SITE + "/", url)


def project_url(url):
    """(canonical project URL, project id); ValueError for any other URL."""
    match = PROJECT_URL.fullmatch(bare(url)) if isinstance(url, str) else None
    if match is None:
        raise ValueError("Expected an HTTPS Freelancehunt project URL")
    return f"{SITE}/project/{match['slug']}/{match['id']}.html", int(match["id"])


def profile_url(url, role=None):
    """(canonical profile URL, role, login) of an employer or freelancer page."""
    match = PROFILE_URL.fullmatch(bare(url)) if isinstance(url, str) else None
    if match is None or (role is not None and match["role"] != role):
        raise ValueError("Expected an HTTPS Freelancehunt profile URL")
    return profile(match["login"], match["role"]), match["role"], match["login"]


def profile(login, role):
    return f"{SITE}/{role}/{login}.html"


def work_url(url):
    """(canonical work URL, work id) of a portfolio work page."""
    match = WORK_URL.fullmatch(bare(url)) if isinstance(url, str) else None
    if match is None:
        raise ValueError("Expected an HTTPS Freelancehunt portfolio work URL")
    return f"{SITE}/showcase/work/{match['slug']}/{match['id']}.html", int(match["id"])


def reviews_url(role, profile_id, page=1):
    """The reviews endpoint of a profile: role 'employer' or 'developer' (a freelancer)."""
    return f"{SITE}/profile/dofetchreviews/about/{role}/profile/{profile_id}?" + urlencode(
        {"page": page}
    )


def reviews_page(url):
    """(role, profile id, page) of a reviews endpoint URL; ValueError otherwise."""
    match = REVIEWS_URL.fullmatch(bare(url)) if isinstance(url, str) else None
    if match is None:
        raise ValueError("Expected a Freelancehunt reviews endpoint URL")
    pages = parse_qs(urlsplit(url).query).get("page", ["1"])
    if len(pages) != 1 or not pages[0].isdigit() or int(pages[0]) < 1:
        raise ValueError("Invalid reviews page")
    return match["role"], int(match["id"]), int(pages[0])


def feed_page(url):
    """The page number of a projects feed URL of the API; ValueError otherwise."""
    parts = urlsplit(url) if isinstance(url, str) else None
    if parts is None or parts.scheme != "https" or parts.hostname != "api.freelancehunt.com":
        raise ValueError("Expected the Freelancehunt API projects feed")
    if parts.path != FEED_PATH:
        raise ValueError("Expected the Freelancehunt API projects feed")
    query = parse_qs(parts.query)
    numbers = query.get("page[number]", ["1"])
    if len(numbers) != 1 or not numbers[0].isdigit():
        raise ValueError("Invalid projects feed page")
    return int(numbers[0])


def canonical(url):
    """The queue URL of a page, or None when it is no page the collector reads."""
    for reader in (project_url, work_url):
        try:
            return reader(url)[0]
        except ValueError:
            pass
    try:
        return profile_url(url)[0]
    except ValueError:
        pass
    try:
        role, identity, page = reviews_page(url)
        return reviews_url(role, identity, page)
    except ValueError:
        pass
    try:
        feed_page(url)
        return url
    except ValueError:
        return None


def youtube_url(url):
    """The watch URL of a YouTube video link, or None."""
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
        if target.path == "/watch":
            identity = parse_qs(target.query).get("v", [""])[0]
        elif target.path.startswith(("/embed/", "/shorts/", "/live/")):
            identity = target.path.rsplit("/", 1)[-1]
        else:
            identity = ""
    else:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", identity):
        return None
    return "https://www.youtube.com/watch?v=" + identity
