"""Durable single-attempt category transport; every reservation counts toward budget."""

import gzip
from pathlib import Path
import time
from urllib.parse import urlencode
from .fiverr_contracts import read_json, write_json, absolute_path, utc
from .fiverr_providers import request_page
from .fiverr_search import load_provider_credential, scrub_html


def target_url(category, page, offset=-21):
    return (
        "https://www.fiverr.com"
        + category
        + "?"
        + urlencode(
            {
                "source": "pagination",
                "filter": "rating",
                "page": page,
                "offset": offset,
                "limit": 48,
                "showprofessioncampaign": "false",
            }
        )
    )


def fetch(directory, slot, category, page, config, credential=None, requester=request_page):
    """Caller holds collection lock and reserves slots before dispatching workers."""
    directory = Path(directory)
    journal = directory / "attempts" / f"{slot:05d}.json"
    target = target_url(category, page, config.get("offset", -21))
    if journal.exists():
        record = read_json(journal)
        if record["target_url"] != target:
            raise ValueError("reservation_identity_mismatch")
        if record["state"] == "started":
            raise ValueError("request_status_unknown_no_automatic_retry")
        if record["state"] != "reserved":
            return record
    # Resolve credentials before reserving: missing local credentials spend no requests.
    if credential is None:
        credential = load_provider_credential(config)
    record = {
        "slot": slot,
        "category_path": category,
        "page": page,
        "target_url": target,
        "provider": config["provider"],
        "started_at": utc(),
        "state": "started",
    }
    write_json(journal, record)
    started = time.monotonic()
    try:
        response = requester(target, config, credential)
        try:
            record["http_status"] = response.status_code
            record["provider_remaining"] = response.headers.get(
                "x-decodo-plan-remaining"
            ) or response.headers.get("x-smartproxy-plan-remaining")
            record["bytes"] = len(response.content)
            body = scrub_html(response.text, credential)
            path = directory / "responses" / f"{slot:05d}.html.gz"
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(".tmp")
            with gzip.open(temp, "wt", encoding="utf-8") as f:
                f.write(body)
            temp.replace(path)
            record["response_file"] = str(absolute_path(path))
            record["state"] = "received"
        finally:
            response.close()
    except Exception as exc:
        record.update(state="failed", error=type(exc).__name__)
    record["finished_at"] = utc()
    record["seconds"] = round(time.monotonic() - started, 2)
    write_json(journal, record)
    return record
