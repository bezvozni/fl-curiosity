import json
import sqlite3
import hashlib
from pathlib import Path
from contextlib import nullcontext
from ..paths import FREELANCEHUNT_DB
from .shot_spec.download_files import ROOT
from .save_receipts import SaveReceipt
from .project_categories import (
    save_project_categories,
    known_project_categories,
    migrate_project_categories,
)

DATABASE = FREELANCEHUNT_DB


def save_files(
    data,
    *,
    database=DATABASE,
    root=ROOT,
    connection=None,
    project_record_id=None,
    acquisition_id=None,
):
    db = (
        connection
        if connection is not None
        else sqlite3.connect(Path(database).resolve().as_uri() + "?mode=rw", uri=True, timeout=30)
    )
    db.execute("PRAGMA foreign_keys=ON")
    previous_factory = db.row_factory
    db.row_factory = sqlite3.Row
    encode = lambda value: json.dumps(value, ensure_ascii=False)
    attachment = encode(attachment_snapshot(data))
    try:
        with db if connection is None else nullcontext():
            if connection is None:
                db.execute("BEGIN IMMEDIATE")
                migrate_project_categories(db)
            elif not db.in_transaction:
                raise ValueError("Caller must own the file transaction")
            receipt = SaveReceipt(db, acquisition_id, data["kind"], data)
            if receipt.found:
                return receipt.result

            def record():
                return db.execute("INSERT INTO records DEFAULT VALUES").lastrowid

            def person(role):
                value = data.get(role)
                if not value:
                    return None
                rid = record()
                table = "freelancers" if role == "freelancer" else "employers"
                db.execute(
                    f"INSERT INTO {table}(record_id,url,name,observed_at) VALUES(?,?,?,?)",
                    (rid, value["url"], value.get("name"), data["observed_at"]),
                )
                return rid

            if project_record_id is None:
                fid, eid = person("freelancer"), person("employer")
            else:
                owner = db.execute(
                    "SELECT employer_id FROM project_employers WHERE project_record_id=? ORDER BY record_id DESC LIMIT 1",
                    (project_record_id,),
                ).fetchone()
                fid, eid = None, owner[0] if owner else None
            pid = None
            if data.get("project_id"):
                row = db.execute(
                    "SELECT * FROM projects WHERE project_id=? ORDER BY record_id DESC LIMIT 1",
                    (data["project_id"],),
                ).fetchone()
                if project_record_id is not None:
                    existing = db.execute(
                        "SELECT project_id FROM projects WHERE record_id=?", (project_record_id,)
                    ).fetchone()
                    if existing is None or existing[0] != data["project_id"]:
                        raise ValueError("Attachment belongs to another project")
                    pid = project_record_id
                elif data["kind"] == "project_files":
                    pid = record()
                    source, categories = known_project_categories(db, data["project_id"])
                    if "category_ids" in data:
                        source, categories = None, data["category_ids"]
                    db.execute(
                        "INSERT INTO projects(record_id,project_id,url,title,observed_at,attachment,data_json) VALUES(?,?,?,?,?,?,?)",
                        (
                            pid,
                            data["project_id"],
                            data["project_url"],
                            data["title"],
                            data["observed_at"],
                            attachment,
                            encode({"scope": data["scope"], "categories_from_record_id": source}),
                        ),
                    )
                    if categories or "category_ids" in data:
                        save_project_categories(db, pid, categories)
                    if eid is not None:
                        db.execute(
                            "INSERT INTO project_employers(record_id,project_id,project_record_id,employer_id) VALUES(?,?,?,?)",
                            (record(), data["project_id"], pid, eid),
                        )
                else:
                    pid = row["record_id"] if row else None
            bid_record = None
            if data.get("bid_id"):
                row = db.execute(
                    "SELECT * FROM bids WHERE bid_id=? AND project_id=? ORDER BY record_id DESC LIMIT 1",
                    (data["bid_id"], data["project_id"]),
                ).fetchone()
                if row is None:
                    raise ValueError("Unknown bid: collect the project first")
                values = dict(row)
                values.update(
                    record_id=record(), observed_at=data["observed_at"], attachment=attachment
                )
                values["data_json"] = encode(
                    {
                        "scope": data["scope"],
                        "base_record_id": row["record_id"],
                        "details_observed_at": row["observed_at"],
                    }
                )
                if fid is not None:
                    values["freelancer_id"] = fid
                names = list(values)
                db.execute(
                    f"INSERT INTO bids ({','.join(names)}) VALUES ({','.join('?' for _ in names)})",
                    list(values.values()),
                )
                bid_record = values["record_id"]
            collection = record()
            db.execute(
                "INSERT INTO file_collections VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    collection,
                    data["kind"],
                    data["source_url"],
                    data["source_id"],
                    data.get("project_id"),
                    data.get("bid_id"),
                    pid,
                    fid,
                    eid,
                    bid_record,
                    data["title"],
                    data["observed_at"],
                    int(data["complete"]),
                    data["access"],
                    encode(data),
                ),
            )
            if data["kind"] == "showcase":
                save_work_links(
                    db,
                    [
                        {
                            "source_work_id": data["source_id"],
                            "source_url": data["source_url"],
                            "title": data["title"],
                            "description": data.get("description"),
                            "native_json": data["native_json"],
                        }
                    ],
                    observed_at=data["observed_at"],
                    freelancer_record_id=fid,
                    collection_record_id=collection,
                    attachment=attachment,
                )
            if project_record_id is None:
                save_work_links(
                    db,
                    data.get("showcase", []),
                    observed_at=data["observed_at"],
                    project_record_id=pid,
                    bid_record_id=bid_record,
                )
            for item in data.get("downloads", []):
                if item["status"] == "downloaded":
                    path = (Path(root) / item["local_path"]).resolve()
                    if not path.is_relative_to((Path(root) / "downloads").resolve()):
                        raise ValueError("File outside downloads")
                    with path.open("rb") as stream:
                        digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    if digest != item["sha256"] or path.stat().st_size != item["bytes"]:
                        raise ValueError("Stored file differs from download")
                db.execute(
                    "INSERT INTO downloaded_files VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        record(),
                        collection,
                        item["url"],
                        item.get("source_work_id"),
                        item["role"],
                        item.get("original_name"),
                        item.get("local_path"),
                        item.get("mime_type"),
                        item.get("bytes"),
                        item.get("sha256"),
                        item["status"],
                        item.get("http_status"),
                        item.get("error"),
                        data["observed_at"],
                        encode(item),
                    ),
                )
            for item in data.get("references", []):
                db.execute(
                    "INSERT INTO file_references VALUES(?,?,?,?,?,?)",
                    (
                        record(),
                        collection,
                        item["url"],
                        item.get("kind", "external"),
                        item.get("name"),
                        data["observed_at"],
                    ),
                )
            receipt.save(collection)
        return collection
    finally:
        db.row_factory = previous_factory
        if connection is None:
            db.close()


def attachment_snapshot(data):
    return {
        "observed_at": data["observed_at"],
        "complete": bool(data["complete"]),
        "access": data["access"],
        "scope": data.get("scope"),
        "files": [
            {
                key: item.get(key)
                for key in (
                    "local_path",
                    "role",
                    "url",
                    "source_work_id",
                    "original_name",
                    "mime_type",
                    "bytes",
                    "sha256",
                    "status",
                    "error",
                )
            }
            for item in data.get("downloads", [])
        ],
        "references": data.get("references", []),
        "issues": data.get("issues", []),
    }


def save_work_links(
    db,
    works,
    *,
    observed_at,
    project_record_id=None,
    bid_record_id=None,
    freelancer_record_id=None,
    collection_record_id=None,
    attachment=None,
):
    seen = set()
    for work in works:
        identity = work["source_work_id"]
        key = (identity, work.get("bid_id"))
        if key in seen:
            continue
        seen.add(key)
        bid = bid_record_id
        if bid is None and work.get("bid_id"):
            row = db.execute(
                "SELECT record_id FROM bids WHERE bid_id=? ORDER BY record_id DESC LIMIT 1",
                (work["bid_id"],),
            ).fetchone()
            bid = row[0] if row else None
        freelancer = freelancer_record_id
        if freelancer is None and bid is not None:
            freelancer = db.execute(
                "SELECT freelancer_id FROM bids WHERE record_id=?", (bid,)
            ).fetchone()[0]
        if freelancer is None and work.get("freelancer"):
            person = work["freelancer"]
            freelancer = db.execute("INSERT INTO records DEFAULT VALUES").lastrowid
            db.execute(
                "INSERT INTO freelancers(record_id,url,name,observed_at) VALUES(?,?,?,?)",
                (freelancer, person["url"], person.get("name"), observed_at),
            )
        record_id = db.execute("INSERT INTO records DEFAULT VALUES").lastrowid
        db.execute(
            "INSERT INTO showcase(record_id,collection_record_id,source_work_id,freelancer_record_id,title,description,source_url,observed_at,native_json,project_record_id,bid_record_id,attachment) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                record_id,
                collection_record_id,
                identity,
                freelancer,
                work.get("title") or "",
                work.get("description"),
                work.get("source_url"),
                observed_at,
                json.dumps(work.get("native_json", work), ensure_ascii=False),
                project_record_id,
                bid,
                attachment,
            ),
        )


def save_project_files(data, **options):
    if data["kind"] != "project_files":
        raise ValueError("Expected project files")
    return save_files(data, **options)


def save_showcase(data, **options):
    if data["kind"] != "showcase":
        raise ValueError("Expected portfolio")
    return save_files(data, **options)


def _schema_snapshot(db):
    return db.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name"
    ).fetchall()


def prepare_database(database=DATABASE):
    db = sqlite3.connect(Path(database).resolve().as_uri() + "?mode=rw", uri=True)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='collector_schema'").fetchone():
        db.close()
        raise ValueError("Expected a separate Freelancehunt shot database")
    schema = (Path(__file__).resolve().parent / "schema.sql").read_text(encoding="utf-8")
    try:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("BEGIN IMMEDIATE")
        before = _schema_snapshot(db)
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "portfolio_works" in tables:
            if "showcase" in tables:
                raise ValueError("Both old and new showcase tables exist")
            db.execute("ALTER TABLE portfolio_works RENAME TO showcase")
            db.execute("DROP INDEX IF EXISTS portfolio_works_source_history")
        row = db.execute("SELECT sql FROM sqlite_master WHERE name='file_collections'").fetchone()
        if row and "'showcase'" not in row[0]:
            definition = schema[schema.index("CREATE TABLE IF NOT EXISTS file_collections (") :]
            definition = definition[: definition.index(";") + 1]
            db.execute(
                definition.replace("IF NOT EXISTS file_collections", "file_collections_new", 1)
            )
            db.execute("INSERT INTO file_collections_new SELECT * FROM file_collections")
            db.execute("DROP TABLE file_collections")
            db.execute("ALTER TABLE file_collections_new RENAME TO file_collections")

        legacy = ("llm_field_evidence", "llm_field_revisions")
        if any(table in tables for table in legacy):
            for table in legacy:
                if table in tables and db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]:
                    raise ValueError("LLM history is not empty; automatic removal refused")
            for table in ("categories", "category_groups"):
                if "llm_revision_id" in {
                    row[1] for row in db.execute(f"PRAGMA table_info({table})")
                }:
                    if db.execute(
                        f"SELECT 1 FROM {table} WHERE llm_revision_id IS NOT NULL LIMIT 1"
                    ).fetchone():
                        raise ValueError("LLM revision is in use")
                    db.execute(f"ALTER TABLE {table} DROP COLUMN llm_revision_id")
            for table in legacy:
                db.execute(f"DROP TABLE IF EXISTS {table}")
        for table in ("projects", "bids"):
            columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            if columns and "attachment" not in columns:
                db.execute(
                    f"ALTER TABLE {table} ADD COLUMN attachment TEXT CHECK(attachment IS NULL OR json_valid(attachment))"
                )
        columns = {row[1] for row in db.execute("PRAGMA table_info(showcase)")}
        if columns and "attachment" not in columns:
            definition = schema[schema.index("CREATE TABLE IF NOT EXISTS showcase (") :]
            definition = definition[: definition.index(";") + 1]
            db.execute(definition.replace("IF NOT EXISTS showcase", "showcase_new", 1))
            names = ",".join(row[1] for row in db.execute("PRAGMA table_info(showcase)"))
            db.execute(f"INSERT INTO showcase_new({names}) SELECT {names} FROM showcase")
            db.execute("DROP TABLE showcase")
            db.execute("ALTER TABLE showcase_new RENAME TO showcase")
        for statement in schema.split(";"):
            if statement.strip():
                db.execute(statement)
        migrate_project_categories(db)
        # The full check validates rows copied while foreign keys were off.
        # Without a schema change no row was touched here, and on the 800 MB
        # live database the scan held the write lock for minutes per start.
        if _schema_snapshot(db) != before and db.execute("PRAGMA foreign_key_check").fetchone():
            raise ValueError("Foreign key check failed")
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()
