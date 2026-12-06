"""Morning report for Upwork and Fiverr: what the night added and why not more.

Read-only: it opens the result databases and status files for reading and makes no request.
For each platform it answers "is the growth since evening complete and correct?":
- the collector: running or stopped and why, last heartbeat, STOP file;
- growth: rows added to each result table and journal in the period;
- freshness and coverage (Upwork): how fast new jobs were found and how many got a job page;
- CAPTCHA: solves per day from captcha-solves.json and their estimated cost (the gateway
  reports no price; set --captcha-usd-per-1000 to the service's price).

    python -X utf8 -B run.py --module fl_curiosity.runs.morning_report --hours 12
"""

import argparse
import json
import sqlite3
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

from . import captcha_ledger
from .artifacts import read_json
from .paths import FIVERR_DATA, FIVERR_V7_DB, UPWORK_DATA, UPWORK_V2_DB

PLATFORMS = {
    "upwork": {
        "state": UPWORK_DATA / "all-orders",
        "database": UPWORK_V2_DB,
        "stop": "STOP",
        "heartbeat": "result.json",
    },
    "fiverr": {
        "state": FIVERR_DATA / "catalogue",
        "database": FIVERR_V7_DB,
        "stop": "stop.requested",
        "heartbeat": "checkpoint.json",
    },
}
HEARTBEAT_STALE = 600
HEAD_STALE = 900


def iso(moment):
    return datetime.fromtimestamp(moment, timezone.utc).isoformat()


def seconds(value):
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (AttributeError, TypeError, ValueError):
        return None


def load(path):
    try:
        return read_json(path) if Path(path).exists() else {}
    except (OSError, ValueError):
        return {}


def read_only(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30)


def growth(db, since):
    """Rows first seen in the period per table; journal rows observed in the period."""
    added = {}
    tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    for table in sorted(tables):
        columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
        column = "first_seen_at" if "first_seen_at" in columns else None
        if table.endswith("_snapshots") or column is None and "observed_at" in columns:
            column = "observed_at"
        if column is None:
            continue
        count = db.execute(
            f"SELECT count(*) FROM {table} WHERE julianday({column}) >= julianday(?)",
            (iso(since),),
        ).fetchone()[0]
        added[table] = count
    return added


def upwork_coverage(db, since, now):
    rows = db.execute(
        "SELECT published_at,first_seen_at,detail_observed_at,availability FROM jobs "
        "WHERE julianday(first_seen_at) >= julianday(?)",
        (iso(since),),
    ).fetchall()
    # Speed counts only jobs published inside the period: older ones come from the slow
    # backfill of the catalogue and say nothing about how fast new jobs are found.
    found, detail, gone, backfilled, waiting = [], [], 0, 0, 0
    for published, first, observed, availability in rows:
        first_at, published_at, observed_at = seconds(first), seconds(published), seconds(observed)
        if published_at is not None and published_at < since:
            backfilled += 1
        elif published_at is not None and first_at is not None:
            found.append(max(0, first_at - published_at))
        if observed_at is not None and first_at is not None:
            detail.append(max(0, observed_at - first_at))
        if availability in ("no_longer_available", "private"):
            gone += 1
        elif observed_at is None:
            waiting += 1

    def minutes(values, pick):
        return round(pick(values) / 60, 1) if values else None

    return {
        "new_jobs": len(rows),
        "published_earlier": backfilled,
        "with_job_page": len(detail),
        "without_job_page": waiting,
        "gone": gone,
        "minutes_publish_to_found_median": minutes(found, statistics.median),
        "minutes_publish_to_found_max": minutes(found, max),
        "minutes_found_to_page_median": minutes(detail, statistics.median),
        "minutes_found_to_page_max": minutes(detail, max),
    }


def collector(name, config, now):
    state = Path(config["state"])
    beat = state / config["heartbeat"]
    status = {
        "stop_file": (state / config["stop"]).exists(),
        "heartbeat_seconds_ago": round(now - beat.stat().st_mtime) if beat.exists() else None,
    }
    if name == "upwork":
        result, worker = load(state / "result.json"), load(state / "worker.json")
        status.update(
            ended=worker.get("ended_at") is not None,
            outcome=worker.get("outcome"),
            fatal=result.get("fatal"),
            head_age_seconds=result.get("head_age_seconds"),
            poll_interval_seconds=result.get("poll_interval_seconds"),
            oldest_detail_wait_seconds=result.get("oldest_detail_wait_seconds"),
            results_errors=result.get("results_errors"),
            last_results_error=result.get("last_results_error"),
        )
    else:
        result, service = load(state / "checkpoint.json"), load(state / "service.json")
        status.update(
            service=service.get("status"),
            status=result.get("status"),
            stop_reason=result.get("stop_reason"),
            v7_pages=result.get("v7_pages"),
            v7_error=result.get("v7_error"),
        )
    return status


def captcha(state, since, now, usd_per_1000):
    first, last = (time.strftime("%Y-%m-%d", time.gmtime(t)) for t in (since, now))
    days = {day: n for day, n in sorted(captcha_ledger.read(state).items()) if first <= day <= last}
    total = sum(days.values())
    return {
        "counted": (Path(state) / captcha_ledger.FILE).exists(),
        "solves_by_day": days,
        "solves": total,
        "estimated_usd": round(total * usd_per_1000 / 1000, 4),
    }


def problems(name, section):
    found = []
    run = section["collector"]
    if run["stop_file"]:
        found.append("лежит STOP")
    if run["heartbeat_seconds_ago"] is None:
        found.append("сборщик ещё не запускался в этой папке")
    elif run["heartbeat_seconds_ago"] > HEARTBEAT_STALE:
        found.append(f"нет пульса {round(run['heartbeat_seconds_ago'] / 60)} мин")
    if name == "upwork":
        if run.get("fatal"):
            found.append("сборщик остановлен ошибкой (fatal)")
        if run.get("head_age_seconds") and run["head_age_seconds"] > HEAD_STALE:
            found.append("свежая выдача не читалась больше 15 мин")
        if run.get("results_errors"):
            found.append(
                f"{run['results_errors']} страниц не записались в v2 (страница в файле сбоя)"
            )
        cover = section.get("coverage") or {}
        if cover.get("without_job_page"):
            found.append(
                f"{cover['without_job_page']} новых заказов пока без страницы заказа (без закрытых и приватных)"
            )
    elif run.get("status") in ("blocked", "paused") or run.get("v7_error"):
        found.append(
            f"сборщик {run.get('status')}: {run.get('stop_reason') or run.get('v7_error')}"
        )
    if section.get("database_missing"):
        found.append("базы результатов ещё нет")
    elif not any(section["growth"].values()):
        found.append("за период ничего не добавилось")
    return found


def build(hours, usd_per_1000, platforms=PLATFORMS, now=None):
    now = time.time() if now is None else now
    since = now - hours * 3600
    report = {"period": {"from": iso(since), "to": iso(now), "hours": hours}, "platforms": {}}
    for name, config in platforms.items():
        section = {"collector": collector(name, config, now), "growth": {}}
        if Path(config["database"]).exists():
            db = read_only(config["database"])
            try:
                section["growth"] = growth(db, since)
                if name == "upwork":
                    section["coverage"] = upwork_coverage(db, since, now)
            finally:
                db.close()
        else:
            section["database_missing"] = True
        section["captcha"] = captcha(config["state"], since, now, usd_per_1000)
        section["problems"] = problems(name, section)
        report["platforms"][name] = section
    report["usd_per_1000"] = usd_per_1000
    return report


def text(report):
    period = report["period"]
    lines = [f"Сбор за {period['hours']} ч ({period['from'][:16]} — {period['to'][:16]} UTC)"]
    for name, section in report["platforms"].items():
        run, solves = section["collector"], section["captcha"]
        lines += ["", name.capitalize() + ": " + ("; ".join(section["problems"]) or "в порядке")]
        details = {k: v for k, v in run.items() if v not in (None, False, {}, [])}
        lines.append("  сборщик: " + ", ".join(f"{k}={v}" for k, v in details.items()))
        lines.append(
            "  прирост: "
            + (", ".join(f"{k} {v}" for k, v in section["growth"].items() if v) or "нет")
        )
        if section.get("coverage"):
            lines.append(
                "  заказы: " + ", ".join(f"{k} {v}" for k, v in section["coverage"].items())
            )
        lines.append(
            (
                f"  CAPTCHA: {solves['solves']} решено, ≈ ${solves['estimated_usd']} "
                f"по ${report['usd_per_1000']} за 1000"
            )
            if solves["counted"]
            else "  CAPTCHA: решения этой площадки ещё не считаются"
        )
    return "\n".join(lines)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    cli.add_argument("--hours", type=float, default=12)
    cli.add_argument(
        "--captcha-usd-per-1000",
        type=float,
        default=2.0,
        help="price of 1000 solves at the CAPTCHA service (an estimate by default)",
    )
    cli.add_argument("--json", action="store_true")
    args = cli.parse_args(argv)
    report = build(args.hours, args.captcha_usd_per_1000)
    print(json.dumps(report, ensure_ascii=False, indent=1) if args.json else text(report))
    return 1 if any(s["problems"] for s in report["platforms"].values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
