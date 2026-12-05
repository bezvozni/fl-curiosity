"""Reviews shared by employer and freelancer profiles.

Embedded JSON of a profile page, the shape of a review page, and the inference that a profile
has no reviews: the site never states it directly."""

import json
import re

from bs4 import BeautifulSoup

NO_RATING = re.compile(r"(?:Оценка|Оцінка)\s*[-–—]")


def inferred_empty(soup):
    """True only without any review component or tab and with an empty rating."""
    if soup.select_one(".profile-details") is None:
        return False
    if soup.select_one('[data-vue-component="ReviewsApp"],#tab-reviews,[href="#tab-reviews"]'):
        return False
    cells = {" ".join(n.get_text(" ", strip=True).split()) for n in soup.select(".stats-cell")}
    ratings = [cell for cell in cells if cell.startswith(("Оценка", "Оцінка"))]
    return len(ratings) == 1 and NO_RATING.fullmatch(ratings[0]) is not None


def apply_inferred(result, raw):
    """Mark the empty result as inferred, unless any review evidence exists."""
    reviews = result["reviews"]
    if (
        (raw.get("interaction") or {}).get("reviews_inferred_empty") is True
        and reviews["source"] == "unavailable"
        and reviews["issues"] == ["reviews_unavailable"]
        and not reviews["items"]
        and not reviews["advertised_count"]
    ):
        result["reviews"] = {
            **reviews,
            "advertised_count": 0,
            "collected_count": 0,
            "source": "inferred_absent",
            "inferred": True,
            "complete": True,
            "issues": [],
        }
    return result


def valid_reviews(value):
    return (
        isinstance(value, dict)
        and value.get("ok") is True
        and type(value.get("totalItemCount")) is int
        and value["totalItemCount"] >= 0
        and type(value.get("pageCount")) is int
        and value["pageCount"] >= 0
        and isinstance(value.get("items"), list)
        and (value["totalItemCount"] == 0 or value["pageCount"] > 0)
    )


def read_json_html(html):
    documents, issues = [], []
    soup = BeautifulSoup(html, "html.parser")
    for node in soup.select(
        'script[type="application/ld+json"],[data-vue-component="ReviewsApp"][data-props]'
    ):
        try:
            value = json.loads(node.get("data-props") or node.get_text())
        except (ValueError, TypeError):
            issues.append(
                {"source": node.get("data-vue-component") or "ld", "error": "invalid_json"}
            )
            continue
        documents.append(
            {
                "kind": "props" if node.has_attr("data-props") else "ld",
                "component": node.get("data-vue-component"),
                "data": value,
            }
        )
    return documents, issues


def profile_complete(data):
    """A profile capture is complete when the page and every review page loaded."""
    load = (data.get("load") or {}).get("complete") is True
    return load and (data.get("reviews") or {}).get("complete") is True
