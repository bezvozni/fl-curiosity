"""Build a fixed filtered-category campaign from already captured discovery data."""

import argparse
from contextlib import closing
import hashlib
from pathlib import Path
import sqlite3
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ...store import unpack
from .. import parser
from ..contracts import cli_error, read_json, write_json

# Every category of the directory, at every level that lists gigs (Ars, 2026-12-05).
DIRECTORY = parser.BASE + "/categories"
ROOT = DIRECTORY
SCHEMA_VERSION = 2
KIND = "fiverr.filtered-category-campaign"
FILTERS = (
    ("seller_language", "uk"),
    ("seller_language", "ru"),
    ("seller_location", "UA"),
    ("seller_location", "RU"),
    ("seller_location", "BY"),
)
SORTS = ("rating", "new")


def _category_path(value):
    if not isinstance(value, str) or not value or any(ord(c) <= 32 for c in value):
        raise ValueError("invalid_campaign_category")
    parts = urlsplit(value)
    if parts.fragment or (parts.query and parse_qsl(parts.query) != [("page", "1")]):
        raise ValueError("invalid_campaign_category")
    # Directory followups have page=1. Filters and other discovery context cannot
    # silently become authorization for a different request when building a plan.
    address = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    return parser.category_path(address)


def build_plan(category_urls):
    """Select every subcategory at every depth, each with five filters and two sorts.

    Single-segment verticals are landing pages without gigs, as in the directory parser.
    """
    if not isinstance(category_urls, (list, tuple)):
        raise ValueError("invalid_campaign_categories")
    root = urlsplit(ROOT).path
    categories = sorted(
        {
            path
            for value in category_urls
            if (path := _category_path(value)).startswith(root + "/")
            and len(path.strip("/").split("/")) >= 3
        }
    )
    if not categories:
        raise ValueError("campaign_categories_missing")
    slices = []
    for path in categories:
        for filter_name, filter_value in FILTERS:
            for sort in SORTS:
                # Retained native client serializes activeFilters into ref using
                # key:value; page-only navigation intentionally omits offset.
                query = urlencode(
                    {"ref": filter_name + ":" + filter_value, "filter": sort, "page": 1}
                )
                slices.append(
                    {
                        "category_path": path,
                        "filter_name": filter_name,
                        "filter_value": filter_value,
                        "sort": sort,
                        "url": parser.BASE + path + "?" + query,
                    }
                )
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND,
        "root": ROOT,
        "categories": categories,
        "slices": slices,
    }


def validate_plan(plan):
    """Reject partial, broadened or differently encoded request matrices."""
    if (
        not isinstance(plan, dict)
        or type(plan.get("schema_version")) is not int
        or plan["schema_version"] != SCHEMA_VERSION
        or plan.get("kind") != KIND
        or plan.get("root") != ROOT
        or not isinstance(plan.get("categories"), list)
    ):
        raise ValueError("invalid_campaign_plan")
    if plan != build_plan(plan["categories"]):
        raise ValueError("campaign_plan_mismatch")
    return plan


def category_urls(plan):
    return tuple(row["url"] for row in validate_plan(plan)["slices"])


def from_queue(queue):
    """Read and hash-check the latest successful native directory; never fetch."""
    path = Path(queue).resolve()
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute(
            "SELECT r.body,r.sha256 FROM tasks t JOIN responses r ON r.task_id=t.id "
            "WHERE t.url=? AND t.kind='listing' AND t.status='done' "
            "AND r.status_code=200 ORDER BY r.fetched_at DESC,t.id DESC LIMIT 1",
            (DIRECTORY,),
        ).fetchone()
    if row is None:
        raise ValueError("campaign_directory_missing")
    body, digest = unpack(row[0]), row[1]
    if not isinstance(body, bytes) or hashlib.sha256(body).hexdigest() != digest:
        raise ValueError("campaign_directory_hash_mismatch")
    page = parser.parse(body, DIRECTORY, "listing")
    if not page.complete:
        raise ValueError("campaign_directory_incomplete")
    return build_plan([request.url for request in page.followups if request.kind == "listing"])


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--queue", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        plan = from_queue(args.queue)
        if args.output.exists():
            if read_json(args.output) != plan:
                raise ValueError("campaign_already_exists_with_different_plan")
        else:
            write_json(args.output, plan)
    except (OSError, sqlite3.Error, ValueError) as error:
        return cli_error(KIND, error)
    print(str(args.output.resolve()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
