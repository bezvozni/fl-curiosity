"""Append-only seller project storage beside gig observations, without inventing gig ownership."""

from . import fiverr_observations as store


def initialize(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS portfolio_projects("
        "row_id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations,"
        "username TEXT NOT NULL,project_id TEXT NOT NULL,title TEXT NOT NULL,"
        "content_complete INTEGER NOT NULL,raw_json TEXT NOT NULL CHECK(json_valid(raw_json)),"
        "UNIQUE(row_id,observation_id))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS portfolio_media("
        "row_id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations,"
        "project_id TEXT NOT NULL,position INTEGER,scope TEXT NOT NULL,kind TEXT,"
        "raw_json TEXT NOT NULL CHECK(json_valid(raw_json)),UNIQUE(row_id,observation_id),"
        "FOREIGN KEY(project_id,observation_id) REFERENCES portfolio_projects(row_id,observation_id))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS portfolio_media_links("
        "row_id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations,"
        "media_row_id TEXT NOT NULL,url TEXT NOT NULL,source_path TEXT NOT NULL,"
        "requires_resolution INTEGER NOT NULL,"
        "FOREIGN KEY(media_row_id,observation_id) REFERENCES portfolio_media(row_id,observation_id))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS portfolio_download_events("
        "download_id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations,"
        "media_link_id TEXT NOT NULL REFERENCES portfolio_media_links,started_at TEXT NOT NULL,"
        "finished_at TEXT NOT NULL,status TEXT NOT NULL,http_status INTEGER,content_type TEXT,"
        "byte_size INTEGER,file_sha256 TEXT,local_path TEXT,error TEXT,provider TEXT NOT NULL)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS portfolio_download_link "
        "ON portfolio_download_events(media_link_id,finished_at)"
    )


def put_project(db, record, *, source_id, run_id, acquisition_id, observed_at, url, context):
    """Keep a complete native project and the exact observed attachment references."""
    data = record["data"]
    project = data["source"]
    oid, added = store.append_observation(
        db,
        source_id,
        "portfolio_project",
        project,
        observed_at=observed_at,
        source_url=url,
        provider="hub",
        run_id=run_id,
        context=context,
        acquisition_id=acquisition_id,
    )
    if not added:
        return oid
    row_id = store.identity(oid, "portfolio_project")
    db.execute(
        "INSERT INTO portfolio_projects VALUES(?,?,?,?,?,?,?)",
        (
            row_id,
            oid,
            data["username"],
            str(project["id"]),
            record["title"],
            int(data["content_complete"]),
            store.encode(project),
        ),
    )
    references = data["media_references"]
    for index, node in enumerate(project["items"]["nodes"]):
        path = f"items.nodes[{index}]"
        media_id = store.identity(oid, path)
        content_type = (node.get("attachment") or {}).get("contentType")
        db.execute(
            "INSERT INTO portfolio_media VALUES(?,?,?,?,?,?,?)",
            (
                media_id,
                oid,
                row_id,
                index + 1,
                "seller_portfolio_project",
                content_type,
                store.encode(node),
            ),
        )
        for reference in references:
            field = reference["source_path"]
            if field.startswith(path + "."):
                db.execute(
                    "INSERT INTO portfolio_media_links VALUES(?,?,?,?,?,?)",
                    (
                        store.identity(media_id, field),
                        oid,
                        media_id,
                        reference["url"],
                        field,
                        int(reference["requires_resolution"]),
                    ),
                )
    return oid
