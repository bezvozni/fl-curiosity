import json
import sqlite3
from pathlib import Path
from .shot_freelancer import freelancer_url
from .save_files import save_work_links
from .save_receipts import SaveReceipt

from ..paths import FREELANCEHUNT_DATA

DATABASE = FREELANCEHUNT_DATA / "freelancehunt.sqlite"


def save_freelancer(data, database=DATABASE, *, acquisition_id=None):
    url, username = freelancer_url(data["url"])
    url = "https://freelancehunt.com/freelancer/" + username + ".html"
    db = sqlite3.connect(Path(database).resolve().as_uri() + "?mode=rw", uri=True, timeout=30)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            receipt = SaveReceipt(db, acquisition_id, "freelancer", data)
            if receipt.found:
                return receipt.result
            columns = {r[1] for r in db.execute("PRAGMA table_info(freelancers)")}
            for name, definition in (
                ("profile_id", "INTEGER"),
                ("data_json", "TEXT CHECK(data_json IS NULL OR json_valid(data_json))"),
            ):
                if name not in columns:
                    db.execute(f"ALTER TABLE freelancers ADD COLUMN {name} {definition}")
            rid = db.execute("INSERT INTO records DEFAULT VALUES").lastrowid
            db.execute(
                "INSERT INTO freelancers(record_id,url,name,observed_at,profile_id,data_json) VALUES(?,?,?,?,?,?)",
                (
                    rid,
                    url,
                    data["name"],
                    data["observed_at"],
                    data.get("profile_id"),
                    json.dumps(data, ensure_ascii=False),
                ),
            )
            works = [
                {
                    "source_work_id": w["work_id"],
                    "source_url": w.get("source_url"),
                    "title": w.get("title"),
                    "description": w.get("description"),
                    "native_json": w,
                }
                for w in data["portfolio"]["items"]
            ]
            save_work_links(db, works, observed_at=data["observed_at"], freelancer_record_id=rid)
            receipt.save(rid)
        return rid
    finally:
        db.close()
