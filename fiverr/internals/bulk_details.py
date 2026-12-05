"""Bounded asyncio + thread pipeline: cards file -> raw gig files -> parser -> common DB."""

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from pathlib import Path
import secrets
import shutil
import sys
import threading
import time
import uuid
import math
from ..contracts import (
    absolute_path,
    read_json,
    write_json,
    run_lock,
    utc,
    identity,
    file_cli_error,
)
from .search import canonical_fiverr_url, load_provider_credential
from .gig_loader import load_gig
from .gig import parse_gig
from ..db.gig_writer import save_gig
from .config import transport as validate_transport
from ..fetch.providers import MAX_WORKERS
from ... import telemetry
from ..db import observations as store

BASE = Path(__file__).parents[1]


def validate(config):
    if config["schema_version"] != 1:
        raise ValueError("unsupported_contract")
    if config["producer_key"] != "fiverr_bulk_details":
        raise ValueError("invalid_producer_key")
    for key, maximum in [
        ("workers", MAX_WORKERS),
        ("max_gigs", 1000000),
        ("max_requests", 1000000),
        ("min_free_bytes", 2**63 - 1),
    ]:
        if type(config.get(key)) is not int or not 1 <= config[key] <= maximum:
            raise ValueError("invalid_" + key)
    validate_transport(config)
    if not isinstance(config.get("source_history"), str) or not config["source_history"].strip():
        raise ValueError("source_history_required")


def prepare(request, directory):
    config = {
        "schema_version": 1,
        "collection_id": "bulk-" + uuid.uuid4().hex,
        "created_at": utc(),
        "provider": "hub",
        "producer_key": "fiverr_bulk_details",
        "workers": 8,
        "timeout": 180,
        "country": "us",
        "session_number": secrets.randbelow(2**31),
        "database": str(store.DEFAULT_DATABASE),
        "min_free_bytes": 2 * 1024**3,
        **request,
    }
    config["run_directory"] = str(absolute_path(directory))
    validate(config)
    source = absolute_path(config["input_cards"])
    data = read_json(source)
    if isinstance(data, dict) and data.get("kind") == "fiverr.categories.result":
        source = Path(data["cards_file"])
        data = read_json(source)
    values = data.get("results") if isinstance(data, dict) else data
    if not isinstance(values, list):
        raise ValueError("expected_card_list")
    items = []
    seen = set()
    for value in values:
        card = {"details_url": value} if isinstance(value, str) else value
        url = canonical_fiverr_url(card.get("details_url") or card.get("url"))
        if not url:
            raise ValueError("invalid_gig_url")
        key = str(card.get("gig_id") or url)
        if key in seen:
            continue
        seen.add(key)
        items.append({"url": url, **({"gig_id": card["gig_id"]} if card.get("gig_id") else {})})
        if len(items) >= config["max_gigs"]:
            break
    if not items:
        raise ValueError("empty_card_list")
    config.update(
        database=str(absolute_path(config["database"])),
        input_cards=str(source),
        card_collection_id=data.get("collection_id") if isinstance(data, dict) else None,
        items_count=len(items),
        items_sha256=identity(items),
        items_file=str(absolute_path(directory / "items.json")),
        input_request_sha256=identity(request),
    )
    write_json(directory / "items.json", items)
    write_json(directory / "config.json", config)
    return config, items


@telemetry.worker("пакетный сбор")
async def run_bulk(
    config,
    items,
    directory,
    *,
    loader=load_gig,
    credential_loader=load_provider_credential,
    requester=None,
):
    from ..parsing.availability import classify_saved
    from .collection_health import POLICY, Health, exception_details, hard_failure

    directory = Path(directory)
    started = time.monotonic()
    # Operational throttling can change without rewriting immutable collection provenance.
    execution_path = directory / "execution.json"
    execution = read_json(execution_path) if execution_path.exists() else {}
    if set(execution) - {"workers", "min_request_interval_seconds", "recover_429"}:
        raise ValueError("invalid_execution_fields")
    recover_429 = execution.get("recover_429", False)
    if type(recover_429) is not bool:
        raise ValueError("invalid_recover_429")
    workers = execution.get("workers", config["workers"])
    interval = execution.get("min_request_interval_seconds", 0)
    if type(workers) is not int or not 1 <= workers <= config["workers"]:
        raise ValueError("invalid_execution_workers")
    if type(interval) not in (int, float) or not math.isfinite(interval) or not 0 <= interval <= 60:
        raise ValueError("invalid_request_interval")
    execution = {
        "workers": workers,
        "min_request_interval_seconds": interval,
        "recover_429": recover_429,
    }
    store.initialize(config["database"])
    with store.connection(config["database"]) as db, db:
        sid = store.ensure_source(
            db,
            "gig_url_list",
            config["collection_id"],
            name="Пакет подробных гигов " + config["collection_id"],
            locator=config["items_file"],
            metadata={
                "items_count": len(items),
                "items_sha256": identity(items),
                "card_collection_id": config.get("card_collection_id"),
            },
            provenance_description=config["source_history"],
        )
        store.ensure_run(db, config["collection_id"], sid, "bulk_details", config)
    stop = asyncio.Event()
    writer_lock = asyncio.Lock()
    indices = iter(enumerate(items))
    start_lock = asyncio.Lock()
    next_start = 0
    request_start_lock = threading.Lock()
    next_request_start = 0
    count = len(list((directory / "attempts").glob("*.json")))
    results = {}
    fatal = None
    health = Health()
    credential = None
    credential_lock = threading.Lock()

    def lazy_credential(cfg):
        nonlocal credential
        with credential_lock:
            if credential is None:
                credential = credential_loader(cfg)
        return credential

    def halt(reason):
        nonlocal fatal
        if fatal is None:
            fatal = reason
        stop.set()

    async def thread_stage(function, *args, **kwargs):
        # Cancellation cannot stop a thread's HTTP request or transaction.
        # Close admission first, then let its durable stage finish before returning.
        pending = loop.run_in_executor(
            stage_executor, copy_context().run, partial(function, *args, **kwargs)
        )
        try:
            return await asyncio.shield(pending)
        except asyncio.CancelledError as cancellation:
            stop.set()
            while not pending.done():
                try:
                    await asyncio.shield(pending)
                except asyncio.CancelledError:
                    continue
            # Retrieve the original stage result/error without losing a completed artifact.
            pending.result()
            raise cancellation

    def paced_request(*args, **options):
        nonlocal next_request_start
        from ..fetch.providers import request_page

        # File/credential preparation can delay a reserved slot. Pace again at
        # the actual requester boundary, without serializing response downloads.
        with request_start_lock:
            while True:
                if stop.is_set() or (directory / "stop.requested").exists():
                    raise ValueError("request_cancelled_before_network")
                delay = next_request_start - time.monotonic()
                if delay <= 0:
                    break
                time.sleep(min(delay, 0.05))
            next_request_start = time.monotonic() + interval
        return (requester or request_page)(*args, **options)

    async def request_slot():
        nonlocal next_start
        async with start_lock:
            delay = max(0, next_start - time.monotonic())
            if delay:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
            if (directory / "stop.requested").exists():
                stop.set()
            if stop.is_set():
                return False
            next_start = time.monotonic() + interval
            return True

    def report(reason):
        saved = sum(r.get("state") == "saved" for r in results.values())
        failed = sum(r.get("state") == "failed" for r in results.values())
        unavailable = sum(r.get("state") == "unavailable" for r in results.values())
        result = {
            "schema_version": 1,
            "kind": "fiverr.bulk_details.result",
            "collection_id": config["collection_id"],
            "card_collection_id": config.get("card_collection_id"),
            "database": config["database"],
            "run_directory": str(absolute_path(directory)),
            "items_total": len(items),
            "saved_gigs": saved,
            "failed_gigs": failed,
            "unavailable_gigs": unavailable,
            "pending_gigs": len(items) - saved - failed - unavailable,
            "deferred_gigs": sum(bool(r.get("deferred_after_control")) for r in results.values()),
            "requests_reserved": count,
            "max_requests": config["max_requests"],
            "workers": workers,
            "configured_workers": config["workers"],
            "execution": execution,
            "queue_capacity": workers,
            "policy": POLICY,
            "health": health.snapshot(),
            "complete": saved + unavailable == len(items),
            "finished": len(results) == len(items),
            "ok": saved + unavailable == len(items),
            "stop_reason": reason,
            "error": fatal,
            "elapsed_seconds": round(time.monotonic() - started, 2),
            "updated_at": utc(),
        }
        write_json(directory / "result.json", result)
        with store.connection(config["database"]) as db, db:
            store.run_event(db, config["collection_id"], result)
        telemetry.progress(result)
        return result

    def diagnostic(index, state, raw, stage, *, exc=None, evidence=None):
        # Immutable event file first; DB failure must not destroy that evidence.
        event_id = uuid.uuid4().hex
        path = absolute_path(directory / "diagnostics" / f"{index//250:03d}" / (event_id + ".json"))
        acquisition = (raw or {}).get("acquisition_id") or f"bulk:{config['collection_id']}:{index}"
        journal = absolute_path(
            directory / "raw" / f"{index//250:03d}" / "transport" / identity(acquisition)
        )
        event = {
            "schema_version": 1,
            "event_id": event_id,
            "logged_at": utc(),
            "collection_id": config["collection_id"],
            "source_id": sid,
            "producer_key": config["producer_key"],
            "index": index,
            "item": items[index],
            "stage": stage,
            "outcome": "unavailable" if evidence else "failed",
            "state": state,
            "acquisition_id": acquisition,
            "observed_at": (raw or {}).get("observed_at"),
            "request_file": str(absolute_path(directory / "requests" / f"{index:06d}.json")),
            "transport_journal": str(journal.with_suffix(".json")),
            "transport": (raw or {}).get("transport"),
            "html_file": (raw or {}).get("raw_file"),
            "loader_error": (raw or {}).get("error"),
            "loader_exception": (raw or {}).get("exception"),
            "loader_failure_stage": (raw or {}).get("failure_stage"),
            "exception": exception_details(exc) if exc else None,
            "evidence": evidence,
            "diagnostic_file": str(path),
            "policy": POLICY,
            "execution": execution,
        }
        write_json(path, event)
        with store.connection(config["database"]) as db, db:
            oid, _ = store.append_observation(
                db,
                sid,
                "gig_availability" if evidence else "gig_collection_failure",
                event,
                observed_at=event["observed_at"] or event["logged_at"],
                source_url=items[index]["url"],
                provider=config["provider"],
                run_id=config["collection_id"],
                context={"item_index": index},
                acquisition_id="diagnostic:" + event_id,
            )
        return {**state, "diagnostic_file": str(path), "diagnostic_observation_id": oid}

    def save_parsed(index, state):
        receipt = save_gig(
            state["parsed_file"],
            directory / "saved" / f"{index//250:03d}" / "gig.json",
            config["database"],
            source_id=sid,
            run_id=config["collection_id"],
            context={
                "item_index": index,
                "card_collection_id": config.get("card_collection_id"),
                "input_cards": config.get("input_cards"),
            },
        )
        return {**state, "state": "saved", "receipt_file": str(receipt)}

    async def worker():
        nonlocal count
        while not stop.is_set():
            if (directory / "stop.requested").exists():
                stop.set()
                break
            try:
                index, item = next(indices)
            except StopIteration:
                break
            state_path = directory / "state" / f"{index:06d}.json"
            state = {"index": index}
            raw = None
            stage = "state"
            fresh = False
            try:
                prior = read_json(state_path) if state_path.exists() else {}
                state = {**prior, "index": index}
                if prior.get("deferred_after_control"):
                    from .bulk_recovery import verify_deferral

                    verify_deferral(config, directory, prior)
                    results[index] = prior
                    continue
                # Terminal states were written only after their DB commit or diagnostic event.
                # Re-reading 10k+ of them after every 429 recovery cost ~25 minutes.
                if (
                    prior.get("state") == "saved"
                    and prior.get("receipt_file")
                    and Path(prior["receipt_file"]).exists()
                ) or (prior.get("state") == "unavailable" and prior.get("diagnostic_file")):
                    results[index] = prior
                    continue
                if prior.get("raw_file"):
                    raw_path = Path(prior["raw_file"])
                else:
                    if not await request_slot():
                        break
                    if (
                        min(
                            shutil.disk_usage(directory).free,
                            shutil.disk_usage(Path(config["database"]).parent).free,
                        )
                        < config["min_free_bytes"]
                    ):
                        raise ValueError("insufficient_free_disk_space")
                    attempt = directory / "attempts" / f"{index:06d}.json"
                    if not attempt.exists():
                        if count >= config["max_requests"]:
                            stop.set()
                            break
                        count += 1
                        fresh = True
                        write_json(
                            attempt, {"index": index, "url": item["url"], "reserved_at": utc()}
                        )
                    req = directory / "requests" / f"{index:06d}.json"
                    write_json(
                        req,
                        {
                            "item": item,
                            "config": {
                                k: config[k]
                                for k in (
                                    "provider",
                                    "hub_provider",
                                    "timeout",
                                    "country",
                                    "session_number",
                                )
                                if k in config
                            },
                            "acquisition_id": f"bulk:{config['collection_id']}:{index}",
                        },
                    )
                    opts = {"credential_loader": lazy_credential}
                    if interval:
                        opts["requester"] = paced_request
                    elif requester is not None:
                        opts["requester"] = requester
                    stage = "load"
                    raw_path = await thread_stage(
                        loader, req, directory / "raw" / f"{index//250:03d}" / "gig.json", **opts
                    )
                stage = "state"
                raw = read_json(raw_path)
                state = {"index": index, "state": "raw_saved", "raw_file": str(raw_path)}
                write_json(state_path, state)
                stage = "validate_response"
                if not raw.get("ok"):
                    evidence = await thread_stage(classify_saved, raw)
                    if evidence:
                        state = {**state, "state": "unavailable", "evidence": evidence}
                        stage = "diagnostic"
                        state = diagnostic(index, state, raw, stage, evidence=evidence)
                    else:
                        raise ValueError(raw.get("error") or "loader_failed")
                else:
                    # At most workers raw files wait here. A single writer keeps DB writes bounded.
                    stage = "parse"
                    parsed = await thread_stage(
                        parse_gig,
                        state["raw_file"],
                        directory / "parsed" / f"{index//250:03d}" / "gig.json",
                    )
                    state = {**state, "parsed_file": str(parsed)}
                    stage = "write"
                    async with writer_lock:
                        state = await thread_stage(save_parsed, index, state)
                    if fresh:
                        reason = health.observe("parse", False)
                        if reason:
                            halt(reason)
                if fresh:
                    reason = health.observe("transport", False)
                    if reason:
                        halt(reason)
            except Exception as exc:
                details = exception_details(exc)
                state = {
                    **state,
                    "state": "failed",
                    "error": details["code"],
                    "failure_stage": stage,
                }
                reason = hard_failure(exc, stage, raw)
                if reason:
                    halt(reason)
                elif fresh:
                    reason = health.observe("parse" if stage == "parse" else "transport", True)
                    if reason:
                        halt(reason)
                try:
                    state = diagnostic(index, state, raw, stage, exc=exc)
                except Exception as logging_exc:
                    # Disk/DB faults are global, even if the original error was item-specific.
                    halt("diagnostic_" + exception_details(logging_exc)["code"])
            try:
                write_json(state_path, state)
                results[index] = state
                if len(results) % 10 == 0 or stop.is_set():
                    status = report("stopping" if stop.is_set() else "running")
                    print(
                        f"Saved {status['saved_gigs']}/{len(items)}; unavailable {status['unavailable_gigs']}; failed {status['failed_gigs']}; requests {count}",
                        file=sys.stderr,
                        flush=True,
                    )
            except Exception as exc:
                halt("progress_" + exception_details(exc)["code"])
                raise

    loop = asyncio.get_running_loop()
    stage_executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="fiverr-stage")
    try:
        report("running")
        # No producer/consumer deadlock if writing fails: every worker owns its item.
        outcomes = await asyncio.gather(*(worker() for _ in range(workers)), return_exceptions=True)
    finally:
        closing = loop.run_in_executor(None, stage_executor.shutdown, True)
        cancellation = None
        while True:
            try:
                await asyncio.shield(closing)
                break
            except asyncio.CancelledError as error:
                if closing.cancelled():
                    raise
                cancellation = error
        if cancellation is not None:
            raise cancellation
    for outcome in outcomes:
        if isinstance(outcome, BaseException):
            raise outcome
    reason = (
        "error"
        if fatal
        else (
            "stopped_by_file"
            if (directory / "stop.requested").exists()
            else "completed" if len(results) == len(items) else "request_budget_exhausted"
        )
    )
    write_json(directory / "references.json", [results[i] for i in sorted(results)])
    return report(reason)


def bulk_file(input_path, output_path):
    request = read_json(input_path)
    directory = absolute_path(
        request.get("run_directory") or absolute_path(output_path).parent / "bulk-details"
    )
    with run_lock(directory):
        if (directory / "config.json").exists():
            config = read_json(directory / "config.json")
            items = read_json(config["items_file"])
            validate(config)
            if identity(items) != config["items_sha256"]:
                raise ValueError("input_snapshot_changed")
            if identity(request) != config["input_request_sha256"]:
                raise ValueError("resume_config_mismatch")
        else:
            config, items = prepare(request, directory)
        while True:
            result = asyncio.run(run_bulk(config, items, directory))
            if result.get("error") != "http_429" or not result.get("execution", {}).get(
                "recover_429"
            ):
                break
            from .bulk_recovery import recover_rate_limit

            recovery = recover_rate_limit(config, directory, result)
            if recovery["recovered"]:
                continue
            result.update(
                recovery=recovery,
                requests_reserved=len(list((directory / "attempts").glob("*.json"))),
                updated_at=utc(),
            )
            write_json(directory / "result.json", result)
            with store.connection(config["database"]) as db, db:
                store.run_event(db, config["collection_id"], result)
            break
    write_json(output_path, result)
    return absolute_path(output_path)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    args = ap.parse_args()
    try:
        path = bulk_file(args.input, args.output)
        print(str(path))
        raise SystemExit(0 if read_json(path)["complete"] else 2)
    except Exception as exc:
        raise SystemExit(file_cli_error("fiverr.bulk_details.result", exc, args.output))
