"""One persisted, budgeted probe after a global HTTP 429 pause. Caller owns run_lock."""

from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
import time
from ..contracts import read_json, write_json, utc, identity
from .gig_loader import load_gig
from .gig import parse_gig
from ..db.gig_writer import save_gig
from .collection_health import exception_details
from ..db import observations as store

MIN_PAUSE_SECONDS = 120
MIN_GOOD_BETWEEN_PROBES = 20
STALE_LIMIT_SECONDS = 3600


def retry_time(raw):
    transport = raw.get("transport", {})
    finished = datetime.fromisoformat(transport.get("finished_at") or raw["observed_at"])
    due = finished + timedelta(seconds=MIN_PAUSE_SECONDS)
    header = transport.get("headers", {}).get("retry-after")
    if header:
        try:
            hint = (
                finished + timedelta(seconds=int(header))
                if str(header).isdigit()
                else parsedate_to_datetime(header)
            )
            if hint.tzinfo is None:
                hint = hint.replace(tzinfo=timezone.utc)
            due = max(due, hint)
        except (ValueError, TypeError, OverflowError):
            pass
    return due


def stale_limit(raw, now=None):
    transport = raw.get("transport", {})
    finished = datetime.fromisoformat(transport.get("finished_at") or raw["observed_at"])
    return ((now or datetime.now(timezone.utc)) - finished).total_seconds() > STALE_LIMIT_SECONDS


def wait_until(due, stop_path):
    while not stop_path.exists():
        seconds = (due - datetime.now(timezone.utc)).total_seconds()
        if seconds <= 0:
            return True
        time.sleep(min(1, seconds))
    return False


def verify_deferral(config, directory, state):
    proof = read_json(state["deferred_after_control"])
    if proof["deferred_index"] != state["index"]:
        raise ValueError("deferral_index_mismatch")
    receipt = read_json(proof["control_receipt_file"])
    if receipt["run_id"] != config["collection_id"]:
        raise ValueError("deferral_run_mismatch")
    with store.connection(config["database"]) as db:
        found = db.execute(
            "SELECT 1 FROM gigs JOIN observations USING(observation_id) WHERE observation_id=? AND run_id=?",
            (receipt["observation_id"], config["collection_id"]),
        ).fetchone()
    if not found:
        raise ValueError("deferral_control_not_in_database")


def defer_with_control(config, directory, index, control_state):
    directory = Path(directory)
    state_path = directory / "state" / f"{index:06d}.json"
    original = read_json(state_path)
    if control_state["state"] != "saved" or control_state["index"] == index:
        raise ValueError("invalid_control_gig")
    proof = {
        "deferred_index": index,
        "control_index": control_state["index"],
        "control_receipt_file": control_state["receipt_file"],
        "original_state": original,
        "reason": "Another gig was validated and committed after the 429; retain this item for later investigation",
        "recorded_at": utc(),
    }
    path = (
        directory / "rate-recovery" / ("deferred-" + identity(original["raw_file"])[:20] + ".json")
    )
    if path.exists():
        proof = read_json(path)
    else:
        write_json(path, proof)
    state = {**original, "deferred_after_control": str(path.resolve())}
    verify_deferral(config, directory, state)
    write_json(state_path, state)
    with store.connection(config["database"]) as db, db:
        store.run_event(db, config["collection_id"], proof)
    return str(path.resolve())


def recover_rate_limit(config, directory, result, *, loader=load_gig, wait=wait_until):
    directory = Path(directory)
    if result.get("error") != "http_429":
        return {"recovered": False, "reason": "not_rate_limited"}
    history = directory / "rate-recovery"
    history.mkdir(exist_ok=True)
    states = {int(p.stem): read_json(p) for p in (directory / "state").glob("*.json")}
    selected = [
        s
        for s in states.values()
        if s.get("state") == "failed"
        and s.get("error") == "http_429"
        and not s.get("deferred_after_control")
    ]
    if not selected:
        return {"recovered": False, "reason": "no_rate_limited_item"}
    state = min(selected, key=lambda s: s["index"])
    original = read_json(state["raw_file"])
    successful = sorted(
        (
            read_json(p)
            for p in history.glob("*-next.json")
            if read_json(p).get("outcome") == "continued"
        ),
        key=lambda e: e["finished_at"],
    )
    # Resume replays saved 429 files without network. Only a recent 429 is a recurrence;
    # an old one has outlived any cooldown and gets the ordinary single probe.
    if (
        successful
        and result["saved_gigs"] - successful[-1]["saved_gigs_after_probe"]
        < MIN_GOOD_BETWEEN_PROBES
        and not stale_limit(original)
    ):
        return {"recovered": False, "reason": "rate_limit_recurred_before_20_new_gigs"}
    token = identity(original["acquisition_id"])[:20]
    event_path = history / (token + "-next.json")
    if event_path.exists() and read_json(event_path).get("outcome") == "failed":
        return {
            "recovered": False,
            "reason": "previous_recovery_probe_failed",
            "event_file": str(event_path.resolve()),
        }
    items = read_json(config["items_file"])
    # Probe a genuinely uncollected item. A valid result becomes useful data,
    # while the original failed item keeps its immutable error evidence.
    index = next((i for i in range(len(items)) if i not in states), None)
    if index is None:
        return {"recovered": False, "reason": "no_uncollected_control_gig"}
    # After a crash reuse the exact reserved control item.
    if event_path.exists():
        index = read_json(event_path)["control_index"]
    due = retry_time(original)
    if (due - datetime.now(timezone.utc)).total_seconds() > 3600:
        return {
            "recovered": False,
            "reason": "retry_after_exceeds_one_hour",
            "retry_after": due.isoformat(),
        }
    paused = {
        **result,
        "stop_reason": "cooldown",
        "retry_at": due.isoformat(),
        "updated_at": utc(),
        "recovery_policy": {
            "probe_limit": 1,
            "probe_kind": "next_uncollected_gig",
            "min_pause_seconds": MIN_PAUSE_SECONDS,
            "min_good_between_probes": MIN_GOOD_BETWEEN_PROBES,
        },
    }
    write_json(directory / "result.json", paused)
    with store.connection(config["database"]) as db, db:
        store.run_event(db, config["collection_id"], paused)
    if not wait(due, directory / "stop.requested"):
        return {"recovered": False, "reason": "stopped_by_file"}
    acquisition = f"bulk:{config['collection_id']}:{index}"
    reservation = directory / "attempts" / f"{index:06d}.json"
    if (
        not reservation.exists()
        and len(list((directory / "attempts").glob("*.json"))) >= config["max_requests"]
    ):
        return {"recovered": False, "reason": "request_budget_exhausted"}
    event = {
        "index": state["index"],
        "control_index": index,
        "started_at": utc(),
        "event_file": str(event_path.resolve()),
        "original_state": state,
        "acquisition_id": acquisition,
        "saved_gigs_before_probe": result["saved_gigs"],
        "outcome": "started",
    }
    write_json(event_path, event)
    if not reservation.exists():
        record = {
            "index": index,
            "url": items[index]["url"],
            "acquisition_id": acquisition,
            "reserved_at": utc(),
            "purpose": "Single next-gig control after 429 cooldown",
        }
        write_json(reservation, record)
        with store.connection(config["database"]) as db, db:
            db.execute(
                "INSERT INTO attempt_events VALUES(?,?,?,?,?)",
                (
                    identity(acquisition, "rate-control"),
                    config["collection_id"],
                    acquisition,
                    utc(),
                    store.encode(record),
                ),
            )
    try:
        request = directory / "requests" / f"{index:06d}.json"
        write_json(
            request,
            {
                "item": items[index],
                "config": {
                    k: config[k]
                    for k in ("provider", "hub_provider", "timeout", "country", "session_number")
                    if k in config
                },
                "acquisition_id": acquisition,
            },
        )
        raw_path = loader(request, directory / "raw" / f"{index//250:03d}" / "gig.json")
        raw = read_json(raw_path)
        event["raw_file"] = str(raw_path)
        event["transport"] = raw.get("transport")
        event["html_file"] = raw.get("raw_file")
        if not raw.get("ok"):
            raise ValueError(raw.get("error") or "recovery_loader_failed")
        parsed = parse_gig(raw_path, directory / "parsed" / f"{index//250:03d}" / "gig.json")
        event["parsed_file"] = str(parsed)
        with store.connection(config["database"]) as db:
            sid = db.execute(
                "SELECT source_id FROM collection_runs WHERE run_id=?", (config["collection_id"],)
            ).fetchone()[0]
        receipt = save_gig(
            parsed,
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
        control = {
            "index": index,
            "state": "saved",
            "raw_file": str(raw_path),
            "parsed_file": str(parsed),
            "receipt_file": str(receipt),
            "recovery_file": str(event_path.resolve()),
        }
        write_json(directory / "state" / f"{index:06d}.json", control)
        event["deferral_file"] = defer_with_control(config, directory, state["index"], control)
        event.update(
            outcome="continued",
            receipt_file=str(receipt),
            saved_gigs_after_probe=result["saved_gigs"] + 1,
        )
    except Exception as exc:
        event.update(outcome="failed", exception=exception_details(exc))
        if event.get("raw_file"):
            write_json(
                directory / "state" / f"{index:06d}.json",
                {
                    "index": index,
                    "state": "failed",
                    "raw_file": event["raw_file"],
                    "error": event["exception"]["code"],
                    "recovery_file": str(event_path.resolve()),
                },
            )
    event["finished_at"] = utc()
    write_json(event_path, event)
    with store.connection(config["database"]) as db, db:
        store.run_event(db, config["collection_id"], event)
    return {
        "recovered": event["outcome"] == "continued",
        "reason": event["outcome"],
        "event_file": str(event_path.resolve()),
    }
