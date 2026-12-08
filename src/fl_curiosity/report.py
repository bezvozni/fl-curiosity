"""Morning report for Upwork and Fiverr: what the night added and why not more.

Read-only: it opens the result databases and status files for reading and makes no request.
For each platform it answers "is the growth since evening complete and correct?":
- the collector: running or stopped and why, last heartbeat;
- growth: rows added to each result table and journal in the period;
- freshness and coverage (Upwork): how fast new jobs were found and how many got a job page;
CAPTCHA is not counted here: solving and its cost belong to the request gateway.

    python -X utf8 -B run.py --module fl_curiosity.runs.morning_report --hours 12
"""

import argparse
import json
import sqlite3
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

from .artifacts import read_json
from .paths import FIVERR_DATA, FIVERR_DB, UPWORK_DATA, UPWORK_DB

PLATFORMS = {
    "upwork": {
        "state": UPWORK_DATA / "collect",
        "database": UPWORK_DB,
        "heartbeat": "status.json",
    },
    "fiverr": {
        "state": FIVERR_DATA / "collect",
        "database": FIVERR_DB,
        "heartbeat": "status.json",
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
    if "queue" in tables and any(name.endswith("_version") for name in tables):
        return layout_growth(db, since, tables)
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


def layout_growth(db, since, tables):
    """The shared layout (storage): new entities and new versions per entity table."""
    added = {}
    for table in sorted(tables):
        columns = {row[1] for row in db.execute(f'PRAGMA table_info("{table}")')}
        if "first_seen_at" not in columns:
            continue
        added[f"{table} new"] = db.execute(
            f'SELECT count(*) FROM "{table}" WHERE julianday(first_seen_at) >= julianday(?)',
            (iso(since),),
        ).fetchone()[0]
        if table + "_version" in tables:
            added[f"{table} versions"] = db.execute(
                f'SELECT count(*) FROM "{table}_version" '
                "WHERE julianday(observed_at) >= julianday(?)",
                (iso(since),),
            ).fetchone()[0]
    added["files"] = db.execute(
        "SELECT count(*) FROM files WHERE julianday(downloaded_at) >= julianday(?)", (iso(since),)
    ).fetchone()[0]
    return added


JOBS = """
SELECT j.first_seen_at,
    coalesce(j.published_at, c.published_at),
    (SELECT min(observed_at) FROM job_version v WHERE v.job_id=j.job_id),
    j.availability
FROM job_current j
LEFT JOIN job_card c ON c.job_id=j.job_id
WHERE julianday(j.first_seen_at) >= julianday(?)
"""


def upwork_coverage(db, since, now):
    rows = db.execute(JOBS, (iso(since),)).fetchall()
    head = db.execute("SELECT max(done_at) FROM queue WHERE kind='head'").fetchone()[0]
    head_at = seconds(head)
    # Speed counts only jobs published inside the period: older ones come from the slow
    # backfill of the catalogue and say nothing about how fast new jobs are found.
    found, detail, gone, backfilled, waiting = [], [], 0, 0, 0
    for first, published, observed, availability in rows:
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
        "head_age_seconds": None if head_at is None else round(now - head_at),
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
        "heartbeat_seconds_ago": round(now - beat.stat().st_mtime) if beat.exists() else None,
    }
    result = load(state / "status.json")
    status.update(
        tasks=result.get("tasks"),
        saved=result.get("saved"),
        failed=result.get("failed"),
        media=result.get("media"),
        troubles=result.get("troubles"),
    )
    # integrity.json: the collector's last check of the whole database (storage/integrity.py).
    checked = load(state / "integrity.json")
    if checked:
        status.update(
            data_checked_at=checked.get("checked_at"),
            data_broken={
                item["name"]: item["count"]
                for item in checked.get("findings", [])
                if item.get("kind") == "broken" and item.get("count") != 0
            },
            data_gaps={
                item["name"]: item["count"]
                for item in checked.get("findings", [])
                if item.get("kind") == "gap" and item.get("count")
            },
        )
    return status


def problems(name, section):
    found = []
    run = section["collector"]
    if run["heartbeat_seconds_ago"] is None:
        found.append("сборщик ещё не запускался в этой папке")
    elif run["heartbeat_seconds_ago"] > HEARTBEAT_STALE:
        found.append(f"нет пульса {round(run['heartbeat_seconds_ago'] / 60)} мин")
    if (run.get("tasks") or {}).get("failed"):
        found.append(f"{run['tasks']['failed']} страниц не разобраны или удалены на сайте")
    if run.get("data_broken"):
        broken = ", ".join(f"{name} {count}" for name, count in run["data_broken"].items())
        found.append(f"данные нарушены: {broken} (integrity.json)")
    if run.get("troubles"):
        found.append(f"{run['troubles']} сбоев вокруг очереди (файлы в incidents/)")
    if name == "upwork":
        cover = section.get("coverage") or {}
        if cover.get("head_age_seconds") and cover["head_age_seconds"] > HEAD_STALE:
            found.append("свежая выдача не читалась больше 15 мин")
        if cover.get("without_job_page"):
            found.append(
                f"{cover['without_job_page']} новых заказов пока без страницы заказа (без закрытых и приватных)"
            )
    if section.get("database_missing"):
        found.append("базы результатов ещё нет")
    elif not any(section["growth"].values()):
        found.append("за период ничего не добавилось")
    return found


def build(hours, platforms=PLATFORMS, now=None):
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
        section["problems"] = problems(name, section)
        report["platforms"][name] = section
    return report


def text(report):
    period = report["period"]
    lines = [f"Сбор за {period['hours']} ч ({period['from'][:16]} — {period['to'][:16]} UTC)"]
    for name, section in report["platforms"].items():
        run = section["collector"]
        lines += ["", name.capitalize() + ": " + ("; ".join(section["problems"]) or "в порядке")]
        details = {
            k: v
            for k, v in run.items()
            if v not in (None, False, {}, []) and k not in ("data_broken", "data_gaps")
        }
        lines.append("  сборщик: " + ", ".join(f"{k}={v}" for k, v in details.items()))
        lines.append(
            "  прирост: "
            + (", ".join(f"{k} {v}" for k, v in section["growth"].items() if v) or "нет")
        )
        if run.get("data_gaps"):
            lines.append(
                "  пробелы данных: " + ", ".join(f"{k} {v}" for k, v in run["data_gaps"].items())
            )
        if section.get("coverage"):
            lines.append(
                "  заказы: " + ", ".join(f"{k} {v}" for k, v in section["coverage"].items())
            )
    return "\n".join(lines)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    cli.add_argument("--hours", type=float, default=12)
    cli.add_argument("--json", action="store_true")
    args = cli.parse_args(argv)
    report = build(args.hours)
    print(json.dumps(report, ensure_ascii=False, indent=1) if args.json else text(report))
    return 1 if any(s["problems"] for s in report["platforms"].values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
