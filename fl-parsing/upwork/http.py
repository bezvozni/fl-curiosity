"""Upwork request collection using the shared queue, parser and Hub transport."""

from datetime import datetime, timezone
from dataclasses import asdict
from hashlib import sha256
import json
import time
import threading
from pathlib import Path

from ..artifacts import read_json, run_lock, write_json
from .. import telemetry
from ..runner import collect
from ..store import Store
from ..transport import HubTransport, SolveBudget, REQUEST_DEADLINE_SECONDS, validate_url
from . import parser


def refresh_saved_details(store):
    """Refresh derived fields only; retain source identity, bytes and acquisition time."""
    rows = list(
        store.db.execute(
            "SELECT o.task_id,o.record_id,o.data_json,t.url,r.body,r.sha256 FROM observations o "
            "JOIN tasks t ON t.id=o.task_id JOIN responses r ON r.task_id=t.id "
            "WHERE o.platform='upwork' AND o.kind='job' AND t.kind='detail' AND t.status='done' "
            "ORDER BY r.fetched_at,o.task_id"
        )
    )
    refreshed = 0
    with store.db:
        for row in rows:
            if sha256(row["body"]).hexdigest() != row["sha256"]:
                raise ValueError("upwork_retained_source_hash_mismatch")
            old = json.loads(row["data_json"])
            page = parser.parse(row["body"], row["url"], "detail")
            if len(page.records) != 1 or page.records[0].id != row["record_id"]:
                raise ValueError("upwork_reparse_identity_mismatch")
            new = dict(asdict(page.records[0]), capture_kind="detail")
            # Broader parser changes require separate review; this operation only
            # adds derived server fields to the same retained job/content.
            if any(
                new[field] != old[field] for field in ("id", "kind", "title", "url", "description")
            ):
                raise ValueError("upwork_reparse_content_changed")
            encoded = json.dumps(new, ensure_ascii=False, sort_keys=True)
            if encoded == row["data_json"]:
                continue
            store.db.execute(
                "UPDATE observations SET data_json=? WHERE task_id=? AND record_id=? AND platform=? AND kind=?",
                (encoded, row["task_id"], row["record_id"], "upwork", "job"),
            )
            store.db.execute(
                "UPDATE records SET data_json=?,published_at=COALESCE(?,published_at) "
                "WHERE platform=? AND kind=? AND record_id=? AND data_json=?",
                (encoded, new["published_at"], "upwork", "job", row["record_id"], row["data_json"]),
            )
            refreshed += 1
    return dict(refreshed_observations=refreshed, retained_sources=len(rows))


def project_catalogue(store, catalogue, run_ids):
    """Project committed HTTP observations; replay never fetches or rewrites raw."""
    for run_id in run_ids:
        rows = store.db.execute(
            """SELECT o.data_json,o.task_id,r.fetched_at,r.sha256
            FROM observations o JOIN tasks t ON t.id=o.task_id
            JOIN responses r ON r.task_id=t.id WHERE t.run_id=? ORDER BY o.task_id,o.record_id""",
            (run_id,),
        )
        with catalogue.db:
            for observation in rows:
                record = json.loads(observation["data_json"])
                data = record["data"]
                normalized = data.get("normalized") or {}
                terms = dict(
                    normalized.get("current_terms")
                    or data.get("current_terms")
                    or parser._terms("")
                )
                if "display_symbol" in terms:
                    terms["symbol"] = terms.pop("display_symbol")
                row = {
                    "job_id": record["id"],
                    "job_uid": normalized.get("job_uid"),
                    "title": record["title"],
                    "url": record["url"],
                    "description": record["description"],
                    "current_terms": terms,
                    "client": normalized.get("client") or {},
                    "posted_relative_raw": normalized.get("posted_relative_raw"),
                    "published_at": record.get("published_at"),
                    "description_unit_prices": parser.price_mentions(record["description"])[0],
                    "capture_completeness": {
                        "expansion_finished": False,
                        "unresolved": ["http_no_dynamic_expansion"],
                    },
                    "history_complete": False,
                    "job_payment_amount": None,
                    "parser_version": "http-1",
                    "source_record": record,
                }
                row.update({key: value for key, value in normalized.items() if key not in row})
                provenance = {
                    "method": "hub_http",
                    "observed_at": datetime.fromtimestamp(
                        observation["fetched_at"], timezone.utc
                    ).isoformat(),
                    "source_file": str(store.path.resolve()),
                    "source_sha256": observation["sha256"],
                    "pointer": f'runs/{run_id}/tasks/{observation["task_id"]}/{record["id"]}',
                }
                catalogue.add(
                    "detail" if record["capture_kind"] == "detail" else "card", row, provenance
                )


@telemetry.worker("сбор Upwork")
def collect_run(
    directory,
    sources,
    *,
    provider="auto",
    max_requests=20,
    pause=1,
    phase="all",
    retry_failed=False,
    transport=None,
    catalogue=None,
    item_limit=None,
    excluded_ids=(),
    stop_after=None,
    clock=time.time,
    sleep=time.sleep,
    workers=1,
    transport_factory=None,
    solver_factory=None,
    max_solves=1,
    stop_file=None,
):
    """Resume an identified HTTP run; discovery/details share one durable queue."""
    if (
        type(max_requests) is not int
        or max_requests < 1
        or pause < 0
        or type(workers) is not int
        or not 1 <= workers <= 64
        or type(max_solves) is not int
        or max_solves < 1
        or phase not in ("all", "discovery", "details", "interleaved")
        or any(
            value is not None and (type(value) is not int or value < 1)
            for value in (item_limit, stop_after)
        )
    ):
        raise ValueError("invalid_http_collection_limits")
    if transport is not None and (transport_factory is not None or workers > 1):
        raise ValueError("parallel_requires_independent_transport_factory")
    sources = list(dict.fromkeys(sources))
    if not sources:
        raise ValueError("http_sources_required")
    for source in sources:
        validate_url(source, parser.DOMAINS)
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    config_file = directory / "http-run.json"
    with run_lock(directory / ".http-worker"):
        if not config_file.exists() and any(
            (directory / name).exists() for name in ("queue.json", "crawl-state.json")
        ):
            raise ValueError("legacy_run_requires_import_use_new_http_run")
        identity = {
            "schema_version": 1,
            "method": "hub_http",
            "sources": sources,
            "provider": provider,
            "item_limit": item_limit,
            "excluded_ids": sorted(set(excluded_ids)),
        }
        config = (
            read_json(config_file)
            if config_file.exists()
            else {**identity, "run_ids": {}, "selected_ids": [], "next_kind": "listing"}
        )
        if any(config.get(key) != value for key, value in identity.items()):
            raise ValueError("http_resume_config_mismatch")
        store = Store(directory / "http.sqlite")
        solve_budget = SolveBudget(max_solves)

        def make_transport():
            if transport_factory is not None:
                return transport_factory()
            return HubTransport(
                parser.DOMAINS,
                provider=provider,
                solver=solver_factory() if solver_factory is not None else None,
                max_solves=max_solves,
                solve_budget=solve_budget,
            )

        owner = transport if transport is not None else (make_transport() if workers == 1 else None)
        config_lock = threading.RLock()
        try:
            for source in sources:
                run_id = store.start(
                    parser.NAME,
                    source,
                    scope="full",
                    retry_failed=retry_failed,
                    run_id=config["run_ids"].get(source),
                )
                config["run_ids"][source] = run_id
                # Recover selection if the process stopped after queue commit but
                # before publishing the updated manifest. Never reserve extra IDs.
                for row in store.db.execute(
                    "SELECT url FROM tasks WHERE run_id=? AND kind='detail' ORDER BY id", (run_id,)
                ):
                    identity_id = parser.job_link(row[0])[0]
                    if identity_id not in config["selected_ids"]:
                        config["selected_ids"].append(identity_id)
            write_json(config_file, config)

            def select_followups(page, task):
                with config_lock:
                    result = []
                    scheduled = {
                        parser.job_link(row[0])[0]
                        for run_id in config["run_ids"].values()
                        for row in store.db.execute(
                            "SELECT url FROM tasks WHERE run_id=? AND kind='detail'", (run_id,)
                        )
                    }
                    for request in page.followups:
                        if request.kind == "detail":
                            identity_id = parser.job_link(request.url)[0]
                            if identity_id in config["excluded_ids"] or identity_id in scheduled:
                                continue
                            if identity_id not in config["selected_ids"]:
                                if (
                                    item_limit is not None
                                    and len(config["selected_ids"]) >= item_limit
                                ):
                                    continue
                                config["selected_ids"].append(identity_id)
                            scheduled.add(identity_id)
                        elif item_limit is not None and len(config["selected_ids"]) >= item_limit:
                            continue
                        result.append(request)
                    return result

            def before_request():
                if "last_request_at" in config:
                    elapsed = max(0, clock() - config["last_request_at"])
                    if elapsed < pause:
                        sleep(pause - elapsed)
                # Reserve the pacing timestamp before network I/O, including an
                # interrupted/failed request. Short invocations cannot bypass it.
                with config_lock:
                    config["last_request_at"] = clock()
                    write_json(config_file, config)

            def paced_get(url):
                before_request()
                return owner.get(url)

            from types import SimpleNamespace

            paced = SimpleNamespace(
                get=paced_get,
                claim_seconds=max(
                    getattr(owner, "claim_seconds", 120), int(pause + REQUEST_DEADLINE_SECONDS + 31)
                ),
            )
            ids = list(config["run_ids"].values())

            def detail_count():
                return sum(
                    store.db.execute(
                        "SELECT count(*) FROM tasks WHERE run_id=? AND kind='detail' AND status='done'",
                        (run_id,),
                    ).fetchone()[0]
                    for run_id in ids
                )

            before_details = detail_count()
            remaining = max_requests
            stop_reason = None
            stats = {}
            if workers > 1:
                from ..parallel import execute_queue

                def after_task(task, next_kind):
                    with config_lock:
                        config["next_kind"] = next_kind
                        write_json(config_file, config)

                stats = execute_queue(
                    store,
                    parser,
                    ids,
                    workers=workers,
                    transport_factory=make_transport,
                    max_requests=max_requests,
                    pause=pause,
                    phase=phase,
                    followup_policy=select_followups,
                    before_request=before_request,
                    after_task=after_task,
                    stop_after=stop_after,
                    next_kind=config["next_kind"],
                    stop_requested=(lambda: Path(stop_file).exists()) if stop_file else None,
                )
                remaining -= stats["requests_this_invocation"]
                stop_reason = stats["stop_reason"]
                config["next_kind"] = stats["next_kind"]
                write_json(config_file, config)
            else:
                while remaining:
                    if stop_file and Path(stop_file).exists():
                        stop_reason = "stop_file"
                        break
                    progress = 0
                    for source in sources:
                        if (
                            not remaining
                            or stop_after is not None
                            and detail_count() - before_details >= stop_after
                        ):
                            break
                        kinds = {"discovery": ("listing",), "details": ("detail",)}.get(phase)
                        if phase == "interleaved":
                            kinds = (config["next_kind"],)
                        result = collect(
                            store,
                            parser,
                            paced,
                            source_url=source,
                            run_id=config["run_ids"][source],
                            max_requests=1,
                            pause=0,
                            task_kinds=kinds,
                            followup_policy=select_followups,
                        )
                        used = result["requests_this_invocation"]
                        if not used and phase == "interleaved":
                            other = "detail" if kinds == ("listing",) else "listing"
                            result = collect(
                                store,
                                parser,
                                paced,
                                source_url=source,
                                run_id=config["run_ids"][source],
                                max_requests=1,
                                pause=0,
                                task_kinds=(other,),
                                followup_policy=select_followups,
                            )
                            used = result["requests_this_invocation"]
                        remaining -= used
                        progress += used
                        if phase == "interleaved" and used:
                            config["next_kind"] = (
                                "detail" if config["next_kind"] == "listing" else "listing"
                            )
                        write_json(config_file, config)
                    if stop_after is not None and detail_count() - before_details >= stop_after:
                        stop_reason = "detail_capture_limit"
                        break
                    if not progress:
                        break
            if remaining == 0 and stop_reason is None:
                stop_reason = "request_budget"
            if catalogue is not None:
                project_catalogue(store, catalogue, ids)
            summaries = [store.summary(run_id) for run_id in ids]
            selected = (
                ("listing",)
                if phase == "discovery"
                else ("detail",) if phase == "details" else ("listing", "detail")
            )
            unfinished = sum(
                store.db.execute(
                    "SELECT count(*) FROM tasks WHERE run_id=? AND kind IN ("
                    + ",".join("?" for _ in selected)
                    + ") AND status!='done'",
                    (run_id, *selected),
                ).fetchone()[0]
                for run_id in ids
            )
            discovery_pending = sum(
                store.db.execute(
                    "SELECT count(*) FROM tasks WHERE run_id=? AND kind='listing' AND status!='done'",
                    (run_id,),
                ).fetchone()[0]
                for run_id in ids
            )
            result = {
                "schema_version": 1,
                "method": "hub_http",
                "phase": phase,
                "phase_complete": unfinished == 0
                and not (phase == "details" and discovery_pending),
                "complete": all(r["status"] == "complete" for r in summaries),
                "requests_this_invocation": max_requests - remaining,
                "details_this_invocation": detail_count() - before_details,
                "selected_ids": config["selected_ids"],
                "stop_reason": stop_reason,
                "full_catalogue_complete": False,
                "dynamic_expansion_supported": False,
                "database": str(store.path.resolve()),
                "runs": summaries,
            }
            if workers > 1:
                result.update(
                    {
                        key: stats[key]
                        for key in ("workers", "workers_used", "solves_this_invocation")
                    }
                )
            write_json(directory / "http-result.json", result)
            return result
        finally:
            try:
                if owner is not None:
                    owner.close()
            finally:
                store.close()
