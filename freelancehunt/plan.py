"""What to collect next: the entities a saved page leads to, and whether a capture is complete."""

from .urls import entity


def children(kind, data):
    urls = []
    if kind == "project":
        urls.extend(person["url"] for person in data.get("employers", []))
        urls.extend(bid["author"]["url"] for bid in data["bids"]["items"])
        urls.extend(
            item["source_url"] for item in data.get("showcase", []) if item.get("source_url")
        )
    elif kind == "freelancer":
        urls.extend(
            work["source_url"] for work in data["portfolio"]["items"] if work.get("source_url")
        )
    return list(dict.fromkeys(entity(url)[2] for url in urls))


def capture_complete(kind, data):
    if kind == "project":
        return all(
            (data.get(key) or {}).get("complete") is True for key in ("load", "bids", "attachment")
        )
    if kind == "showcase":
        return data.get("complete") is True
    complete = (data.get("load") or {}).get("complete") is True and (data.get("reviews") or {}).get(
        "complete"
    ) is True
    if kind == "freelancer":
        portfolio = data.get("portfolio") or {}
        complete = (
            complete
            and portfolio.get("complete") is True
            and portfolio.get("links_complete") is True
        )
    return complete
