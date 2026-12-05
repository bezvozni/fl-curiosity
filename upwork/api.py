"""Offline import of the recovered Apify API format, not the official Upwork API.

The paid actor launcher and credential recovery are replaced by explicit saved-response import.
"""

import argparse
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
from datetime import datetime, timezone

from ..paths import UPWORK_API_DB, UPWORK_DATA

DEFAULT_DATABASE = UPWORK_API_DB


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def connect(database=DEFAULT_DATABASE) -> sqlite3.Connection:
    database = Path(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(database)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if tables - {"upwork_run", "upwork_job", "upwork_observation", "sqlite_sequence"}:
        con.close()
        raise ValueError("Expected a separate Upwork API import database")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript("""
        CREATE TABLE IF NOT EXISTS upwork_run (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            cluster TEXT,
            request_json TEXT NOT NULL,
            returned_items INTEGER,
            unique_items INTEGER,
            status TEXT NOT NULL,
            error TEXT
        );
        CREATE TABLE IF NOT EXISTS upwork_job (
            uid TEXT PRIMARY KEY,
            title TEXT,
            description TEXT,
            created_at TEXT,
            published_at TEXT,
            url TEXT,
            category TEXT,
            skills_json TEXT,
            fixed_budget REAL,
            hourly_min REAL,
            hourly_max REAL,
            application_cost INTEGER,
            experience_level TEXT,
            english_level TEXT,
            client_country TEXT,
            client_payment_verified INTEGER,
            client_total_spent REAL,
            client_total_hires INTEGER,
            client_hire_rate REAL,
            client_avg_rate REAL,
            raw_json TEXT NOT NULL,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS upwork_observation (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL,
            uid TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            raw_json TEXT NOT NULL,
            FOREIGN KEY(run_id) REFERENCES upwork_run(id)
        );
        CREATE INDEX IF NOT EXISTS idx_upwork_job_created_at ON upwork_job(created_at);
        CREATE INDEX IF NOT EXISTS idx_upwork_job_category ON upwork_job(category);
        CREATE INDEX IF NOT EXISTS idx_upwork_observation_uid ON upwork_observation(uid);
        """)
    columns = {row[1] for row in con.execute("PRAGMA table_info(upwork_job)")}
    if "published_at" not in columns:
        con.execute("ALTER TABLE upwork_job ADD COLUMN published_at TEXT")
    con.commit()
    return con


def nested(data: dict, *keys, default=None):
    value = data
    for key in keys:
        if not isinstance(value, dict):
            return default
        value = value.get(key)
    return default if value is None else value


def normalize(item: dict) -> dict:
    uid = str(item.get("uid") or item.get("id") or item.get("jobId") or "").strip()
    if not uid:
        raise ValueError("Upwork item has no stable uid")
    skills = item.get("skills") or []
    if isinstance(skills, str):
        skills = [part.strip() for part in skills.split(",") if part.strip()]
    budget = item.get("budget") if isinstance(item.get("budget"), dict) else {}
    client = item.get("client") if isinstance(item.get("client"), dict) else {}
    stats = client.get("stats") if isinstance(client.get("stats"), dict) else {}
    vendor = item.get("vendor") if isinstance(item.get("vendor"), dict) else {}
    hourly = budget.get("hourlyRate") if isinstance(budget.get("hourlyRate"), dict) else {}
    return {
        "uid": uid,
        "title": item.get("title"),
        "description": item.get("description"),
        "created_at": item.get("createdAt") or item.get("date_posted") or item.get("postedOn"),
        "published_at": item.get("publishedAt") or item.get("date_posted") or item.get("postedOn"),
        "url": item.get("externalLink") or item.get("url"),
        "category": item.get("category") or item.get("category_name"),
        "skills_json": json.dumps(skills, ensure_ascii=False),
        "fixed_budget": budget.get("fixedBudget") if budget else item.get("price"),
        "hourly_min": hourly.get("min") if hourly else item.get("price_min"),
        "hourly_max": hourly.get("max") if hourly else item.get("price_max"),
        "application_cost": item.get("applicationCost"),
        "experience_level": vendor.get("experienceLevel") or item.get("experience_level"),
        "english_level": vendor.get("englishLevel") or item.get("qual_pref_english"),
        "client_country": client.get("countryCode") or item.get("client_location"),
        "client_payment_verified": client.get(
            "paymentMethodVerified", item.get("buyer_payment_verified")
        ),
        "client_total_spent": stats.get("totalSpent", item.get("total_spent")),
        "client_total_hires": stats.get("totalHires", item.get("hires")),
        "client_hire_rate": stats.get("hireRate", item.get("hire_rate")),
        "client_avg_rate": stats.get("avgRate", item.get("avg_hourly_rate")),
        "raw_json": json.dumps(item, ensure_ascii=False, separators=(",", ":")),
    }


def save_items(con: sqlite3.Connection, run_id: int, items: list[dict]) -> int:
    seen = set()
    observed_at = utc_now()
    for item in items:
        row = normalize(item)
        seen.add(row["uid"])
        con.execute(
            """INSERT INTO upwork_job (
                uid,title,description,created_at,published_at,url,category,skills_json,fixed_budget,
                hourly_min,hourly_max,application_cost,experience_level,english_level,
                client_country,client_payment_verified,client_total_spent,
                client_total_hires,client_hire_rate,client_avg_rate,raw_json,first_seen,last_seen
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(uid) DO UPDATE SET
                title=excluded.title, description=excluded.description,
                created_at=excluded.created_at, published_at=excluded.published_at,
                url=excluded.url, category=excluded.category,
                skills_json=excluded.skills_json, fixed_budget=excluded.fixed_budget,
                hourly_min=excluded.hourly_min, hourly_max=excluded.hourly_max,
                application_cost=excluded.application_cost,
                experience_level=excluded.experience_level, english_level=excluded.english_level,
                client_country=excluded.client_country,
                client_payment_verified=excluded.client_payment_verified,
                client_total_spent=excluded.client_total_spent,
                client_total_hires=excluded.client_total_hires,
                client_hire_rate=excluded.client_hire_rate,
                client_avg_rate=excluded.client_avg_rate,
                raw_json=excluded.raw_json, last_seen=excluded.last_seen""",
            tuple(
                row[k]
                for k in (
                    "uid",
                    "title",
                    "description",
                    "created_at",
                    "published_at",
                    "url",
                    "category",
                    "skills_json",
                    "fixed_budget",
                    "hourly_min",
                    "hourly_max",
                    "application_cost",
                    "experience_level",
                    "english_level",
                    "client_country",
                    "client_payment_verified",
                    "client_total_spent",
                    "client_total_hires",
                    "client_hire_rate",
                    "client_avg_rate",
                    "raw_json",
                )
            )
            + (observed_at, observed_at),
        )
        con.execute(
            "INSERT INTO upwork_observation(run_id,uid,observed_at,raw_json) VALUES(?,?,?,?)",
            (run_id, row["uid"], observed_at, row["raw_json"]),
        )
    return len(seen)


def import_response(path, database=DEFAULT_DATABASE):
    path = Path(path)
    body = path.read_bytes()
    items = json.loads(body.decode("utf-8-sig"))
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise ValueError("Expected an API item array")
    # Validate every native identity before writing any observation.
    for item in items:
        normalize(item)
    source = {
        "file": str(path.resolve()),
        "sha256": hashlib.sha256(body).hexdigest(),
        "method": "saved_apify_api_response",
    }
    with closing(connect(database)) as db, db:
        cur = db.execute(
            "INSERT INTO upwork_run(started_at,cluster,request_json,status) VALUES(?,?,?,?)",
            (utc_now(), "offline-api", json.dumps(source), "running"),
        )
        run = cur.lastrowid
        unique = save_items(db, run, items)
        db.execute(
            "UPDATE upwork_run SET finished_at=?,returned_items=?,unique_items=?,status='complete' WHERE id=?",
            (utc_now(), len(items), unique, run),
        )
    return {
        "run_id": run,
        "items": len(items),
        "unique_items": unique,
        "database": str(Path(database).resolve()),
        "network": False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--db", type=Path, default=DEFAULT_DATABASE)
    args = parser.parse_args(argv)
    print(json.dumps(import_response(args.file, args.db), ensure_ascii=False))


if __name__ == "__main__":
    main()
