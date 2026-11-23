import json
import sqlite3
from pathlib import Path
from .shot_employer import employer_url

DATABASE = Path(__file__).resolve().parent / "state/freelancehunt.sqlite"


def save_employer(data, database=DATABASE):
    _, username = employer_url(data["url"])
    db = sqlite3.connect(Path(database).resolve().as_uri() + "?mode=rw", uri=True, timeout=30)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            columns = {r[1] for r in db.execute("PRAGMA table_info(employers)")}
            for name, definition in (
                ("profile_id", "INTEGER"),
                ("data_json", "TEXT CHECK(data_json IS NULL OR json_valid(data_json))"),
            ):
                if name not in columns:
                    db.execute(f"ALTER TABLE employers ADD COLUMN {name} {definition}")
            rid = db.execute("INSERT INTO records DEFAULT VALUES").lastrowid
            db.execute(
                "INSERT INTO employers(record_id,url,name,observed_at,profile_id,data_json) VALUES(?,?,?,?,?,?)",
                (
                    rid,
                    "https://freelancehunt.com/employer/" + username + ".html",
                    data["name"],
                    data["observed_at"],
                    data.get("profile_id"),
                    json.dumps(data, ensure_ascii=False),
                ),
            )
        return rid
    finally:
        db.close()
