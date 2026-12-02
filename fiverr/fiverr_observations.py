"""Append-only Fiverr observations. Platform IDs never identify stored rows."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import time
import uuid

VERSION = 6
from ..paths import FIVERR_DATA
from .fiverr_contracts import encode, identity, utc

DEFAULT_DATABASE = FIVERR_DATA / "observations.sqlite"


SCHEMA = """
CREATE TABLE sources(source_id INTEGER PRIMARY KEY,source_key TEXT NOT NULL UNIQUE,
 source_type TEXT NOT NULL,name TEXT NOT NULL,locator TEXT,metadata_json TEXT NOT NULL CHECK(json_valid(metadata_json)),
 provenance_description TEXT NOT NULL CHECK(length(trim(provenance_description))>0),created_at TEXT);
CREATE TABLE source_notes(note_id TEXT PRIMARY KEY,source_id INTEGER NOT NULL REFERENCES sources,
 created_at TEXT NOT NULL,body TEXT NOT NULL CHECK(length(trim(body))>0));
CREATE TABLE collection_runs(run_id TEXT PRIMARY KEY,source_id INTEGER NOT NULL REFERENCES sources,
 kind TEXT NOT NULL,created_at TEXT,config_json TEXT NOT NULL CHECK(json_valid(config_json)),loaded_at TEXT NOT NULL,
 UNIQUE(run_id,source_id));
CREATE TABLE run_events(event_seq INTEGER PRIMARY KEY,event_id TEXT NOT NULL UNIQUE,
 run_id TEXT NOT NULL REFERENCES collection_runs,logged_at TEXT NOT NULL,status_json TEXT NOT NULL CHECK(json_valid(status_json)));
CREATE TABLE attempt_events(event_id TEXT PRIMARY KEY,run_id TEXT NOT NULL REFERENCES collection_runs,
 record_key TEXT NOT NULL,logged_at TEXT NOT NULL,record_json TEXT NOT NULL CHECK(json_valid(record_json)));
CREATE TABLE observations(observation_id TEXT PRIMARY KEY,source_id INTEGER NOT NULL REFERENCES sources,
 kind TEXT NOT NULL,observed_at TEXT,loaded_at TEXT NOT NULL,source_url TEXT,provider TEXT,
 run_id TEXT REFERENCES collection_runs,context_json TEXT NOT NULL CHECK(json_valid(context_json)),
 payload_sha256 TEXT NOT NULL,payload_json TEXT NOT NULL CHECK(json_valid(payload_json)),
 FOREIGN KEY(run_id,source_id) REFERENCES collection_runs(run_id,source_id));
CREATE INDEX obs6_source_time ON observations(source_id,observed_at);
CREATE TABLE users(row_id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations,
 platform_user_id TEXT,username TEXT,raw_json TEXT NOT NULL CHECK(json_valid(raw_json)),UNIQUE(row_id,observation_id));
CREATE TABLE sellers(row_id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations,
 seller_id TEXT,user_row_id TEXT REFERENCES users,raw_json TEXT NOT NULL CHECK(json_valid(raw_json)),
 UNIQUE(row_id,observation_id),FOREIGN KEY(user_row_id,observation_id) REFERENCES users(row_id,observation_id));
CREATE TABLE gigs(row_id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations,
 gig_id TEXT,seller_row_id TEXT REFERENCES sellers,details_url TEXT,title TEXT,
 packages_json TEXT CHECK(packages_json IS NULL OR json_valid(packages_json)),raw_json TEXT NOT NULL CHECK(json_valid(raw_json)),
 UNIQUE(row_id,observation_id),FOREIGN KEY(seller_row_id,observation_id) REFERENCES sellers(row_id,observation_id));
CREATE INDEX obs6_gig_time ON gigs(gig_id,observation_id);
CREATE TABLE categories(row_id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations,
 category_id TEXT,parent_row_id TEXT REFERENCES categories,name TEXT,raw_json TEXT NOT NULL CHECK(json_valid(raw_json)),
 UNIQUE(row_id,observation_id),FOREIGN KEY(parent_row_id,observation_id) REFERENCES categories(row_id,observation_id));
CREATE TABLE gig_categories(row_id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations,
 gig_row_id TEXT NOT NULL REFERENCES gigs,category_row_id TEXT NOT NULL REFERENCES categories,role TEXT NOT NULL,
 FOREIGN KEY(gig_row_id,observation_id) REFERENCES gigs(row_id,observation_id),
 FOREIGN KEY(category_row_id,observation_id) REFERENCES categories(row_id,observation_id));
CREATE TABLE reviews(row_id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations,
 review_id TEXT,gig_row_id TEXT NOT NULL REFERENCES gigs,author_row_id TEXT REFERENCES users,
 rating REAL,created_at TEXT,raw_json TEXT NOT NULL CHECK(json_valid(raw_json)),
 FOREIGN KEY(gig_row_id,observation_id) REFERENCES gigs(row_id,observation_id),
 FOREIGN KEY(author_row_id,observation_id) REFERENCES users(row_id,observation_id));
CREATE TABLE media(row_id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations,
 gig_row_id TEXT NOT NULL REFERENCES gigs,position INTEGER,scope TEXT NOT NULL,kind TEXT,
 raw_json TEXT NOT NULL CHECK(json_valid(raw_json)),UNIQUE(row_id,observation_id),
 FOREIGN KEY(gig_row_id,observation_id) REFERENCES gigs(row_id,observation_id));
CREATE TABLE media_links(row_id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations,
 media_row_id TEXT NOT NULL REFERENCES media,url TEXT NOT NULL,source_path TEXT NOT NULL,
 requires_resolution INTEGER NOT NULL CHECK(requires_resolution IN(0,1)),UNIQUE(row_id,observation_id),
 FOREIGN KEY(media_row_id,observation_id) REFERENCES media(row_id,observation_id));
CREATE TABLE download_events(download_id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations,
 media_link_id TEXT NOT NULL REFERENCES media_links,started_at TEXT NOT NULL,finished_at TEXT NOT NULL,
 status TEXT NOT NULL,http_status INTEGER,content_type TEXT,byte_size INTEGER,file_sha256 TEXT,
 local_path TEXT,error TEXT,provider TEXT NOT NULL,
 FOREIGN KEY(media_link_id,observation_id) REFERENCES media_links(row_id,observation_id));
CREATE TABLE search_pages(observation_id TEXT PRIMARY KEY REFERENCES observations,
 run_id TEXT NOT NULL REFERENCES collection_runs,page INTEGER NOT NULL CHECK(page>0),
 has_more INTEGER NOT NULL CHECK(has_more IN(0,1)),UNIQUE(run_id,page));
CREATE TABLE search_hits(row_id TEXT PRIMARY KEY,observation_id TEXT NOT NULL REFERENCES observations,
 gig_row_id TEXT NOT NULL REFERENCES gigs,position_on_page INTEGER,source_path TEXT,section TEXT NOT NULL,
 FOREIGN KEY(gig_row_id,observation_id) REFERENCES gigs(row_id,observation_id));
"""


def create_schema(db):
    for sql in SCHEMA.split(";"):
        if sql.strip():
            db.execute(sql)
    db.execute("""CREATE VIEW search_queries AS SELECT source_id AS query_id,name AS query_text
      FROM sources WHERE source_type='search_query' """)
    db.execute("""CREATE VIEW search_runs AS SELECT r.run_id,r.source_id,r.created_at,
      r.config_json,json_extract(r.config_json,'$.provider') AS provider,
      e.status_json,json_extract(e.status_json,'$.complete') AS complete,
      json_extract(e.status_json,'$.stop_reason') AS stop_reason
      FROM collection_runs r LEFT JOIN run_events e ON e.event_seq=(SELECT max(e2.event_seq)
        FROM run_events e2 WHERE e2.run_id=r.run_id) WHERE r.kind='search' """)
    db.execute(
        """CREATE VIEW query_gigs AS SELECT s.name AS query_text,p.run_id,o.observed_at AS fetched_at,
      p.page,h.position_on_page,g.gig_id,g.row_id AS gig_row_id,g.details_url,r.complete,
      EXISTS(SELECT 1 FROM json_each(r.status_json,'$.pages_collected') WHERE value=p.page) AS included
      FROM search_hits h JOIN search_pages p USING(observation_id) JOIN observations o USING(observation_id)
      JOIN gigs g ON g.row_id=h.gig_row_id JOIN sources s ON s.source_id=o.source_id
      JOIN search_runs r ON r.run_id=p.run_id WHERE h.section='search' """
    )
    db.execute(
        """CREATE VIEW source_observations AS SELECT o.source_id,g.gig_id,g.row_id AS gig_row_id,
      o.observation_id,o.kind AS observation_type,o.observed_at,o.loaded_at,o.provider,
      g.raw_json AS payload_json,o.context_json FROM gigs g JOIN observations o USING(observation_id)"""
    )
    db.execute(
        """CREATE VIEW gig_sources AS SELECT source_id,gig_id,min(observed_at) AS first_observed_at,
      max(observed_at) AS last_observed_at,count(*) AS observations_count
      FROM source_observations GROUP BY source_id,gig_id"""
    )
    union = []
    for table, key in [
        ("observations", "observation_id"),
        ("search_pages", "observation_id"),
        *[
            (t, "row_id")
            for t in (
                "users",
                "sellers",
                "gigs",
                "categories",
                "gig_categories",
                "reviews",
                "media",
                "media_links",
                "search_hits",
            )
        ],
        ("download_events", "download_id"),
    ]:
        loaded = "r.finished_at" if table == "download_events" else "o.loaded_at"
        union.append(
            f"SELECT '{table}' AS table_name,r.{key} AS record_id,o.source_id,o.observed_at,{loaded} AS loaded_at FROM {table} r JOIN observations o USING(observation_id)"
        )
    union += [
        "SELECT 'sources',cast(source_id AS TEXT),source_id,NULL,created_at FROM sources",
        "SELECT 'source_notes',note_id,source_id,NULL,created_at FROM source_notes",
        "SELECT 'collection_runs',run_id,source_id,created_at,loaded_at FROM collection_runs",
        "SELECT 'run_events',e.event_id,r.source_id,NULL,e.logged_at FROM run_events e JOIN collection_runs r USING(run_id)",
        "SELECT 'attempt_events',e.event_id,r.source_id,NULL,e.logged_at FROM attempt_events e JOIN collection_runs r USING(run_id)",
    ]
    db.execute(
        """CREATE VIEW record_sources AS SELECT x.*,s.source_type,s.name AS source_name,
      s.provenance_description FROM ("""
        + " UNION ALL ".join(union)
        + ") x JOIN sources s USING(source_id)"
    )


def freeze(db, tables):
    for table in tables:
        for op in ("UPDATE", "DELETE"):
            db.execute(f"""CREATE TRIGGER immutable_{table}_{op.lower()} BEFORE {op} ON "{table}"
              BEGIN SELECT RAISE(ABORT,'Append-only data: create a new observation'); END""")


def ensure_source(
    db, source_type, key, *, name=None, locator=None, metadata=None, provenance_description=None
):
    if (
        not isinstance(source_type, str)
        or not source_type.strip()
        or not isinstance(key, str)
        or not key
    ):
        raise ValueError("Source type and stable key are required")
    skey = encode([source_type, key])
    existing = db.execute("SELECT source_id FROM sources WHERE source_key=?", (skey,)).fetchone()
    if existing:
        return existing[0]
    if provenance_description is None and source_type in ("search_query", "gig_url"):
        provenance_description = (
            f"Источник {source_type}: {name or key}. Зарегистрирован нашим сборщиком Fiverr "
            "для сбора наблюдений и исследования рынка/динамики. Точная история выбора отдельно не записана."
        )
    if not isinstance(provenance_description, str) or not provenance_description.strip():
        raise ValueError("Describe source discovery, acquisition purpose and intended use")
    return db.execute(
        """INSERT INTO sources(source_key,source_type,name,locator,metadata_json,provenance_description,created_at)
      VALUES(?,?,?,?,?,?,?)""",
        (
            skey,
            source_type,
            name or key,
            locator,
            encode(metadata or {}),
            provenance_description,
            utc(),
        ),
    ).lastrowid


def append_observation(
    db,
    source_id,
    kind,
    payload,
    *,
    observed_at,
    source_url=None,
    provider=None,
    run_id=None,
    context=None,
    acquisition_id=None,
):
    oid = acquisition_id or uuid.uuid4().hex
    raw = encode(payload)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    values = (
        source_id,
        kind,
        observed_at or None,
        source_url,
        provider,
        run_id,
        encode(context or {}),
        digest,
        raw,
    )
    previous = db.execute(
        """SELECT source_id,kind,observed_at,source_url,provider,run_id,context_json,
      payload_sha256,payload_json FROM observations WHERE observation_id=?""",
        (oid,),
    ).fetchone()
    if previous:
        if previous != values:
            raise ValueError("Acquisition already exists with different data/context")
        return oid, False
    db.execute(
        "INSERT INTO observations VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (
            oid,
            source_id,
            kind,
            observed_at or None,
            utc(),
            source_url,
            provider,
            run_id,
            encode(context or {}),
            digest,
            raw,
        ),
    )
    return oid, True


def put_user(db, oid, path, username, platform_id=None):
    if username is None and platform_id is None:
        return None
    rid = identity(oid, path)
    raw = {
        "username": username,
        "platform_user_id": str(platform_id) if platform_id is not None else None,
    }
    db.execute(
        "INSERT INTO users VALUES(?,?,?,?,?)",
        (rid, oid, raw["platform_user_id"], username, encode(raw)),
    )
    return rid


def put_categories(db, oid, path, gig_row_id, items):
    parent = None
    for role, cid, name, raw in items:
        if cid is None:
            continue
        rid = identity(oid, path, role)
        db.execute(
            "INSERT INTO categories VALUES(?,?,?,?,?,?)",
            (rid, oid, str(cid), parent, name, encode(raw)),
        )
        db.execute(
            "INSERT INTO gig_categories VALUES(?,?,?,?,?)",
            (identity(rid, "link"), oid, gig_row_id, rid, role),
        )
        parent = rid


def put_media(db, oid, path, gig_row_id, raw, refs, position=None, scope="gig_gallery", kind=None):
    from urllib.parse import urlsplit

    rid = identity(oid, path)
    db.execute(
        "INSERT INTO media VALUES(?,?,?,?,?,?,?)",
        (rid, oid, gig_row_id, position, scope, kind, encode(raw)),
    )
    for field, url in refs.items():
        parts = urlsplit(url)
        if (
            parts.scheme not in ("https", "http")
            or not parts.hostname
            or parts.username
            or parts.password
        ):
            raise ValueError("Invalid public media URL")
        db.execute(
            "INSERT INTO media_links VALUES(?,?,?,?,?,?)",
            (identity(rid, field), oid, rid, url, field, int("PLACEHOLDER" in url)),
        )


def put_card(db, oid, row, path):
    # Required minimal fields stay strict; optional raw card fields are archived.
    for key in ("gig_id", "details_url", "title", "seller_name"):
        if row.get(key) is None or row.get(key) == "":
            raise ValueError("Missing card field: " + key)
    raw = row.get("source", {})
    extended = row.get("field_profile") != "minimal-v1"
    sid = raw.get("seller_id", raw.get("sellerId")) if extended else None
    user = put_user(db, oid, path + ".seller.user", row["seller_name"], sid)
    seller = identity(oid, path + ".seller")
    db.execute(
        "INSERT INTO sellers VALUES(?,?,?,?,?)",
        (
            seller,
            oid,
            str(sid) if sid is not None else None,
            user,
            encode({"username": row["seller_name"], "seller_id": sid}),
        ),
    )
    rid = identity(oid, path)
    packages = encode(row["packages"]) if extended and row.get("packages") is not None else None
    db.execute(
        "INSERT INTO gigs VALUES(?,?,?,?,?,?,?,?)",
        (
            rid,
            oid,
            str(row["gig_id"]),
            seller,
            row["details_url"],
            row["title"],
            packages,
            encode(row),
        ),
    )
    if extended:
        put_categories(
            db,
            oid,
            path + ".category",
            rid,
            [
                (role, raw.get(role), None, {role: raw.get(role)})
                for role in ("category_id", "sub_category_id", "nested_sub_category_id")
            ],
        )
    for i, ref in enumerate(row.get("media_references", [])):
        put_media(
            db,
            oid,
            f"{path}.media[{i}]",
            rid,
            ref,
            {ref["source_path"]: ref["url"]},
            scope=ref.get("scope", "unknown"),
            kind=ref.get("kind"),
        )
    return rid


def put_detail(db, oid, payload, url):
    # Compatibility entry point; normalization lives only in the pure parser.
    from .parser import build_rows
    from .fiverr_gig_writer import insert_rows

    insert_rows(db, oid, build_rows(payload, url, oid))
    return identity(oid, "gig")


def run_identity(run_dir, config):
    return (
        config.get("run_id")
        or hashlib.sha256(
            encode(
                {
                    "directory": Path(run_dir).name,
                    "query": config["query"],
                    "created_at": config.get("created_at"),
                    "session": config.get("session_number"),
                }
            ).encode()
        ).hexdigest()
    )


def ensure_run(db, run_id, source_id, kind, config):
    previous = db.execute(
        "SELECT source_id,kind FROM collection_runs WHERE run_id=?", (run_id,)
    ).fetchone()
    if previous:
        if previous != (source_id, kind):
            raise ValueError("Cannot change run identity/source")
    else:
        db.execute(
            "INSERT INTO collection_runs VALUES(?,?,?,?,?,?)",
            (run_id, source_id, kind, config.get("created_at"), encode(config), utc()),
        )


def run_event(db, run_id, status):
    raw = encode(status)
    eid = identity(run_id, raw)
    db.execute(
        "INSERT INTO run_events(event_id,run_id,logged_at,status_json) VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
        (eid, run_id, utc(), raw),
    )


def persist_search(db, run_id, source_id, config, pages, status, legacy_context=None):
    from urllib.parse import urlencode

    ensure_run(db, run_id, source_id, "search", config)
    for page, data in sorted(pages.items()):
        target = "https://www.fiverr.com/search/gigs?" + urlencode(
            {"query": config["query"], "page": page}
        )
        context = {
            "query": config["query"],
            "page": page,
            "page_context": data.get("context", {}),
            "country_requested": config.get("country"),
            "parser_version": data.get("parser_version"),
        }
        if legacy_context:
            context["migration"] = legacy_context
        oid, added = append_observation(
            db,
            source_id,
            "search_page",
            data,
            observed_at=data.get("fetched_at") or config.get("created_at"),
            source_url=target,
            provider=config.get("provider", "scraperapi"),
            run_id=run_id,
            context=context,
            acquisition_id="search:" + run_id + ":" + str(page),
        )
        if not added:
            continue
        db.execute(
            "INSERT INTO search_pages VALUES(?,?,?,?)", (oid, run_id, page, int(data["has_more"]))
        )
        for section, rows in [
            ("search", data["gigs"]),
            ("recommendation", data.get("supplementary_gigs", [])),
        ]:
            for i, row in enumerate(rows):
                path = f"{section}[{i}]"
                rid = put_card(db, oid, row, path)
                db.execute(
                    "INSERT INTO search_hits VALUES(?,?,?,?,?,?)",
                    (
                        identity(oid, path, "hit"),
                        oid,
                        rid,
                        row.get("position_on_page"),
                        row.get("source_path"),
                        section,
                    ),
                )
    run_event(db, run_id, status)


def persist_run(path, run_dir, config, pages, status):
    run_dir = Path(run_dir)
    run_id = run_identity(run_dir, config)
    with connection(path) as db, db:
        sid = ensure_source(db, "search_query", config["query"])
        # Migration annotation is invariant when replaying an existing archived acquisition.
        existing = db.execute(
            "SELECT context_json FROM observations WHERE run_id=? LIMIT 1", (run_id,)
        ).fetchone()
        migration = json.loads(existing[0]).get("migration") if existing else None
        persist_search(db, run_id, sid, config, pages, status, migration)
        for file in sorted((run_dir / "attempts").glob("*.json")):
            raw = encode(json.loads(file.read_text(encoding="utf-8")))
            db.execute(
                "INSERT INTO attempt_events VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING",
                (identity(run_id, file.name, raw), run_id, file.name, utc(), raw),
            )
    return run_id


def persist_detail(
    database,
    payload,
    *,
    url,
    fetched_at,
    provider,
    source_id=None,
    acquisition_id=None,
    context=None,
    run_id=None,
):
    from urllib.parse import urlsplit

    if urlsplit(url).hostname not in ("www.fiverr.com", "fiverr.com"):
        raise ValueError("Expected Fiverr URL")
    with connection(database) as db, db:
        sid = source_id if source_id is not None else ensure_source(db, "gig_url", url, locator=url)
        oid, added = append_observation(
            db,
            sid,
            "gig_detail",
            payload,
            observed_at=fetched_at,
            source_url=url,
            provider=provider,
            context=context,
            acquisition_id=acquisition_id,
            run_id=run_id,
        )
        if added:
            put_detail(db, oid, payload, url)
    return oid


def import_audit(directory, database=DEFAULT_DATABASE):
    directory = Path(directory)
    report = json.loads((directory / "request-report.json").read_text(encoding="utf-8"))
    payload = json.loads((directory / "page-data.json").read_text(encoding="utf-8"))
    if report.get("http_status") != 200 or report.get("identity_verified") is not True:
        raise ValueError("Unverified saved response")
    if str(payload["general"]["gigId"]) != str(report["gig_id"]):
        raise ValueError("Audit identity mismatch")
    return persist_detail(
        database,
        payload,
        url=report["url"],
        fetched_at=report["started_at"],
        provider=report["provider"],
        acquisition_id="audit:" + identity(directory.name, report["url"], report["started_at"]),
        context={"archive": directory.name},
    )


def migrate(db, version):
    prefix = f"legacy_v{version}_"
    old_tables = [
        r[0]
        for r in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    for kind, name in db.execute(
        "SELECT type,name FROM sqlite_master WHERE type IN('view','trigger')"
    ).fetchall():
        db.execute(f'DROP {kind.upper()} "{name}"')
    for table in old_tables:
        db.execute(f'ALTER TABLE "{table}" RENAME TO "{prefix+table}"')
    create_schema(db)
    if "sources" in old_tables:
        cols = [r[1] for r in db.execute(f"PRAGMA table_info({prefix}sources)")]
        for row in db.execute(f"SELECT * FROM {prefix}sources").fetchall():
            item = dict(zip(cols, row))
            db.execute(
                "INSERT INTO sources VALUES(?,?,?,?,?,?,?,?)",
                (
                    item["source_id"],
                    item["source_key"],
                    item["source_type"],
                    item["name"],
                    item.get("locator"),
                    item.get("metadata_json", "{}"),
                    item.get("provenance_description")
                    or "Исторический источник из прежней базы; история выбора не записана.",
                    None,
                ),
            )
    elif "search_queries" in old_tables:
        for sid, name in db.execute(
            f"SELECT query_id,query_text FROM {prefix}search_queries"
        ).fetchall():
            db.execute(
                "INSERT INTO sources VALUES(?,?,?,?,?,?,?,?)",
                (
                    sid,
                    encode(["search_query", name]),
                    "search_query",
                    name,
                    None,
                    "{}",
                    "Исторический поисковый запрос; сохранён для исследования выдачи. История выбора не записана.",
                    None,
                ),
            )
    if "search_runs" in old_tables:
        cols = [r[1] for r in db.execute(f"PRAGMA table_info({prefix}search_runs)")]
        for values in db.execute(f"SELECT * FROM {prefix}search_runs").fetchall():
            row = dict(zip(cols, values))
            config = json.loads(row["config_json"])
            config.setdefault("provider", row.get("provider", "hub"))
            pages = {
                p: json.loads(raw)
                for p, raw in db.execute(
                    f"SELECT page,payload_json FROM {prefix}search_pages WHERE run_id=?",
                    (row["run_id"],),
                )
            }
            persist_search(
                db,
                row["run_id"],
                row.get("source_id", row.get("query_id")),
                config,
                pages,
                json.loads(row["status_json"]),
                {"from_version": version, "original_loaded_at": None},
            )
        for rid, key, raw in db.execute(
            f"SELECT run_id,attempt_file,record_json FROM {prefix}search_attempts"
        ).fetchall():
            db.execute(
                "INSERT INTO attempt_events VALUES(?,?,?,?,?)",
                (identity(rid, key, raw), rid, key, utc(), raw),
            )
    if "gig_snapshots" in old_tables:
        for snap, gid, at, provider, url, digest, raw in db.execute(
            f"SELECT * FROM {prefix}gig_snapshots"
        ).fetchall():
            sids = (
                [
                    r[0]
                    for r in db.execute(
                        f"SELECT source_id FROM {prefix}snapshot_sources WHERE snapshot_id=?",
                        (snap,),
                    )
                ]
                if "snapshot_sources" in old_tables
                else []
            )
            if not sids:
                sids = [ensure_source(db, "gig_url", url, locator=url)]
            for sid in sids:
                payload = json.loads(raw)
                oid, _ = append_observation(
                    db,
                    sid,
                    "gig_detail",
                    payload,
                    observed_at=at,
                    source_url=url,
                    provider=provider,
                    acquisition_id=f"legacy-detail:{snap}:{sid}",
                    context={
                        "migration": {
                            "from_version": version,
                            "original_loaded_at": None,
                            "snapshot_id": snap,
                        }
                    },
                )
                put_detail(db, oid, payload, url)
    # Other old rows remain exactly as stored, rather than being passed off as recovered observations.
    for table in old_tables:
        for op in ("INSERT", "UPDATE", "DELETE"):
            db.execute(
                f"""CREATE TRIGGER frozen_{prefix+table}_{op.lower()} BEFORE {op} ON "{prefix+table}"
              BEGIN SELECT RAISE(ABORT,'Historical table is read-only'); END"""
            )


@contextmanager
def connection(path=DEFAULT_DATABASE):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=60)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        # SQLite can return BUSY immediately when two first openers enable WAL.
        for attempt in range(6):
            try:
                db.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or attempt == 5:
                    raise
                time.sleep(0.05 * (2**attempt))
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version != VERSION:
            if version == 0:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
                    raise ValueError("Unrelated database")
                create_schema(db)
            elif 1 <= version <= 5:
                migrate(db, version)
            else:
                raise ValueError("Unsupported database version")
            tables = [
                r[0]
                for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'legacy_%'"
                )
            ]
            freeze(db, tables)
            db.execute(f"PRAGMA user_version={VERSION}")
        # Additive indexes: replay/media lookup must not scan every historical JSON blob.
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='obs6_lookup_ready'"
        ).fetchone():
            for table in (
                "users",
                "sellers",
                "gigs",
                "categories",
                "gig_categories",
                "reviews",
                "media",
                "media_links",
                "download_events",
            ):
                db.execute(
                    f"CREATE INDEX IF NOT EXISTS obs6_lookup_{table} ON {table}(observation_id)"
                )
            db.execute("CREATE INDEX IF NOT EXISTS obs6_lookup_ready ON observations(run_id)")
        from .fiverr_producer_registry import install as install_producers

        install_producers(db)
        db.commit()
        yield db
    finally:
        db.close()


def initialize(path=DEFAULT_DATABASE):
    with connection(path):
        pass


def import_saved_runs(storage, database=DEFAULT_DATABASE):
    from .fiverr_search import read_pages

    result = []
    for file in sorted(Path(storage).glob("*/config.json")):
        config = json.loads(file.read_text(encoding="utf-8"))
        if config.get("raw_only") or not (file.parent / "status.json").exists():
            continue
        result.append(
            persist_run(
                database,
                file.parent,
                config,
                read_pages(file.parent),
                json.loads((file.parent / "status.json").read_text(encoding="utf-8")),
            )
        )
    return result


def record_external_gig(
    db,
    source_id,
    gig_id,
    record_key,
    payload,
    *,
    observed_at=None,
    provider=None,
    locator=None,
    context=None,
):
    if not isinstance(record_key, str) or not record_key:
        raise ValueError("Dataset version/batch and row key are required")
    oid, added = append_observation(
        db,
        source_id,
        "external_record",
        payload,
        observed_at=observed_at,
        source_url=locator,
        provider=provider,
        context={
            **(context or {}),
            "record_key": record_key,
            "gig_id": str(gig_id) if gig_id is not None else None,
        },
        acquisition_id="external:" + identity(source_id, record_key),
    )
    if added:
        db.execute(
            "INSERT INTO gigs VALUES(?,?,?,?,?,?,?,?)",
            (
                identity(oid, "gig"),
                oid,
                str(gig_id) if gig_id is not None else None,
                None,
                payload.get("details_url") if isinstance(payload, dict) else None,
                payload.get("title") if isinstance(payload, dict) else None,
                None,
                encode(payload),
            ),
        )
    return oid
