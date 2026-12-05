from urllib.parse import urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from ..internals.diagnostics import observe_shot


@observe_shot
def collect_projects(category_id, *, fetch, page_number=1):
    categories = category_ids(category_id)
    if type(page_number) is not int or page_number <= 0:
        raise ValueError("Page must be a positive integer")
    if not callable(fetch):
        raise TypeError("fetch must be callable")
    if not categories:
        return []
    query = urlencode([("skills[]", identity) for identity in categories] + [("page", page_number)])
    url = "https://freelancehunt.com/ua/projects?" + query
    # fetch передана из shots: сборщик ссылок не создаёт браузер и не знает его настроек.
    # Первая страница открывается основным вызовом, следующие — операцией paginate.
    # Обе функции помнят одну сессию через замыкание, описанное в make_fetch.
    raw = fetch(url, ready="h1") if page_number == 1 else fetch.paginate(url, ready="h1")
    return parse_projects(raw["html"], raw["url"])


def category_ids(value):
    values = [value] if type(value) is int else value
    if not isinstance(values, list) or any(type(item) is not int or item <= 0 for item in values):
        raise ValueError("Expected a positive category ID or a list of positive category IDs")
    return list(dict.fromkeys(values))


###############################################################################
# HTML
###############################################################################


def parse_projects(html, url):
    soup = BeautifulSoup(html, "html.parser")
    if not soup.select_one("h1"):
        raise RuntimeError("Category content not verified")
    projects = {}
    for card in soup.select("article.project-card"):
        link = card.select_one("a.project-link[href]")
        if link is None:
            raise RuntimeError("Project card has no project link")
        categories = []
        for skill in card.select("a.project-skill[href]"):
            identity = (
                urlsplit(skill["href"]).path.rstrip("/").rsplit("/", 1)[-1].removesuffix(".html")
            )
            if not identity.isdecimal() or int(identity) <= 0:
                raise RuntimeError("Project card has an invalid category ID")
            if int(identity) not in categories:
                categories.append(int(identity))
        if not categories:
            raise RuntimeError("Project card has no categories")
        address = urljoin(url, link["href"])
        project = projects.setdefault(address, {"url": address, "category_ids": []})
        project["category_ids"] = list(dict.fromkeys(project["category_ids"] + categories))
    if not projects and soup.select_one("a.project-link[href]"):
        raise RuntimeError("Project links found outside expected cards")
    return list(projects.values())
