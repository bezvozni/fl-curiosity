"""The public job directory (/freelance-jobs/): the list of public categories, no jobs.

Nothing of the page itself is saved; it leads to the categories (kinds/category.py).
"""

from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from ...kind import Kind
from ...model import ParseError
from ...results import saving
from ..urls import DOMAINS, category_link


def matches(url):
    parts = urlsplit(url)
    return parts.hostname in DOMAINS and parts.path.rstrip("/") == "/freelance-jobs"


def read(soup, url):
    """The category URLs the directory lists, in page order."""
    main = soup.select_one("main")
    heading = main.select_one("h1") if main else None
    if heading is None or heading.get_text(" ", strip=True) != "Find the best freelance jobs":
        raise ParseError("upwork_directory_contract_missing")
    categories = []
    seen = set()
    for anchor in main.select(
        'a.links-list-anchor[href], a[data-test="pathfinder-item-link"][href]'
    ):
        target = category_link(anchor["href"])
        if target not in seen:
            seen.add(target)
            categories.append(target)
    if not categories:
        raise ParseError("upwork_directory_categories_missing")
    return categories


def parse(body, url):
    return {"categories": read(BeautifulSoup(body.decode("utf-8-sig"), "html.parser"), url)}


def records(data):
    return []


save = saving(records)


KIND = Kind(
    kind="directory",
    task="listing",
    matches=matches,
    parse=parse,
    save=save,
    leads_to=lambda data: list(data["categories"]),
    complete=lambda data: bool(data["categories"]),
)
