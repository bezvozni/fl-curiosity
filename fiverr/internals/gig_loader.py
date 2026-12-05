"""Request file -> identified raw gig JSON file. No database writes."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets
import sys
import uuid
from urllib.parse import urlsplit
from ..contracts import (
    absolute_path,
    VERSION,
    RAW,
    utc,
    read_json,
    write_json,
    emit,
    cli_error,
    save_artifact,
    identity,
    run_lock,
)
from .config import transport as validate_transport
from ..fetch.providers import PROVIDERS, request_page
from .search import canonical_fiverr_url, load_provider_credential, scrub_html
from .collection_health import exception_details

INTERRUPTED_GRACE_SECONDS = 120

from ..parsing.page import extract_json


def _fetch_gig(
    item,
    config,
    *,
    credential=None,
    requester=request_page,
    credential_loader=load_provider_credential,
    archive=None,
    acquisition_id=None,
):
    if isinstance(item, str):
        item = {"url": item}
    url = canonical_fiverr_url(item.get("url") or item.get("details_url"))
    if not url:
        raise ValueError("expected_gig_url")
    result = {
        "schema_version": VERSION,
        "kind": RAW,
        "ok": False,
        "acquisition_id": acquisition_id or "gig:" + uuid.uuid4().hex,
        "url": url,
        "observed_at": utc(),
        "provider": config["provider"],
        "payload": None,
        "transport": {"http_status": None, "credits": None},
        "error": None,
        "fetch_state": "started",
    }
    if archive:
        archive = Path(archive)
        archive.parent.mkdir(parents=True, exist_ok=True)
        # Reserve acquisition identity on disk before contacting a paid provider.
        write_json(archive.with_suffix(".json"), result)
    stage = "credentials"
    try:
        if credential is None:
            credential = credential_loader(config)
        stage = "request"
        response = requester(url, config, credential)
        try:
            result["transport"]["http_status"] = response.status_code
            failure = getattr(response, "parser_failure", None)
            if isinstance(failure, dict):
                result["transport"]["failure"] = failure
            result["transport"]["headers"] = {
                str(k).lower(): scrub_html(str(v), credential)
                for k, v in response.headers.items()
                if str(k).lower()
                in (
                    "content-type",
                    "content-length",
                    "retry-after",
                    "x-request-id",
                    "x-su-error",
                    "sa-credit-cost",
                    "x-decodo-task-id",
                    "x-decodo-plan-limit",
                    "x-decodo-plan-remaining",
                    "x-smartproxy-task-id",
                    "x-smartproxy-plan-limit",
                    "x-smartproxy-plan-remaining",
                    "x-task-id",
                    "x-plan-limit",
                    "x-plan-remaining",
                    "ratelimit-policy",
                    "ratelimit-limit",
                    "ratelimit-remaining",
                    "ratelimit-reset",
                    "server",
                    "fvrr-bl-route-id",
                    "fvrr-bl-service-name",
                )
            }
            credits = (
                response.headers.get("sa-credit-cost")
                if config["provider"] == "scraperapi"
                else None
            )
            result["transport"]["credits"] = float(credits) if credits is not None else None
            html = scrub_html(response.text, credential)
        finally:
            response.close()
        if archive:
            stage = "archive"
            raw_path = archive.with_suffix(".html")
            raw_path.write_text(html, encoding="utf-8")
            result["raw_file"] = str(absolute_path(raw_path))
            result["fetch_state"] = "received"
            write_json(archive.with_suffix(".json"), result)
        stage = "validate_response"
        if result["transport"]["http_status"] != 200:
            raise ValueError("http_" + str(result["transport"]["http_status"]))
        if not config.get("raw_only"):
            result["payload"] = extract_json(html, url, item.get("gig_id"))
        else:
            result["kind"] = "fiverr.gig.html"
        result["ok"] = True
    except Exception as exc:
        result["error"] = (
            str(exc)
            if type(exc) is ValueError and str(exc).replace("_", "").isalnum()
            else type(exc).__name__
        )
        result["failure_stage"] = stage
        result["exception"] = exception_details(exc)
    result["transport"]["finished_at"] = utc()
    result["fetch_state"] = "finished"
    if archive:
        write_json(archive.with_suffix(".json"), result)
    return result


def load_gig(input_path, output_path, **transport_overrides):
    """File in -> file out. Request contains item/config/acquisition_id; returns absolute Path."""
    request = read_json(input_path)
    item = request.get("item", request)
    if isinstance(item, str):
        item = {"url": item}
    config = {
        "provider": "hub",
        "country": "us",
        "timeout": 180,
        "session_number": secrets.randbelow(2**31),
        **request.get("config", {}),
    }
    validate_transport(config)
    acquisition = request.get("acquisition_id") or "gig:" + uuid.uuid4().hex
    if not isinstance(acquisition, str) or not acquisition:
        raise ValueError("invalid_acquisition_id")
    reservation = absolute_path(output_path).parent / "transport" / identity(acquisition)
    signature = identity(item, config["provider"], config["country"], config.get("raw_only", False))
    signature_path = reservation.with_suffix(".request.json")
    with run_lock(reservation.parent / (reservation.name + ".lock")):
        if signature_path.exists():
            if read_json(signature_path)["signature"] != signature:
                raise ValueError("acquisition_request_mismatch")
        else:
            write_json(signature_path, {"signature": signature, "acquisition_id": acquisition})
        journal = reservation.with_suffix(".json")
        if journal.exists():
            raw = read_json(journal)
            if raw.get("raw_json_path"):
                path = Path(raw["raw_json_path"])
                saved = read_json(path)
                if saved.get("acquisition_id") != acquisition:
                    raise ValueError("acquisition_file_mismatch")
                return path
            if raw.get("fetch_state") == "received" and raw.get("raw_file"):
                try:
                    if raw["transport"]["http_status"] != 200:
                        raise ValueError("http_" + str(raw["transport"]["http_status"]))
                    if config.get("raw_only"):
                        raw["kind"] = "fiverr.gig.html"
                    else:
                        raw["payload"] = extract_json(
                            Path(raw["raw_file"]).read_text(encoding="utf-8"),
                            raw["url"],
                            item.get("gig_id"),
                        )
                    raw["ok"] = True
                except Exception as exc:
                    raw["error"] = (
                        str(exc)
                        if type(exc) is ValueError and str(exc).replace("_", "").isalnum()
                        else type(exc).__name__
                    )
                raw["fetch_state"] = "finished"
                raw["transport"]["finished_at"] = utc()
                write_json(journal, raw)
            if raw.get("fetch_state") != "finished":
                # A journal older than the transport timeout belongs to a process that died
                # mid-request (crash, reboot). Fail only this item; still never pay twice.
                started = datetime.fromisoformat(raw.get("observed_at"))
                if (datetime.now(timezone.utc) - started).total_seconds() > config[
                    "timeout"
                ] + INTERRUPTED_GRACE_SECONDS:
                    raise ValueError("acquisition_interrupted_no_automatic_retry")
                raise ValueError("acquisition_status_unknown_no_automatic_retry")
        else:
            raw = _fetch_gig(
                item, config, archive=reservation, acquisition_id=acquisition, **transport_overrides
            )
        path = save_artifact(output_path, raw, "raw")
        write_json(
            journal,
            {
                "raw_json_path": str(path),
                "transport": raw["transport"],
                "acquisition_id": raw["acquisition_id"],
                "ok": raw["ok"],
            },
        )
        return path


from ..contracts import file_cli_error


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True, type=Path)
    ap.add_argument("--output", required=True, type=Path)
    args = ap.parse_args()
    try:
        path = load_gig(args.input, args.output)
        print(str(path))
        return 0 if read_json(path)["ok"] else 2
    except Exception as exc:
        return file_cli_error(RAW, exc, args.output)


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
