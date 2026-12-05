"""Offline, resumable imports of the actual local Fiverr archive formats."""

from contextlib import closing
import csv
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from urllib.parse import urlsplit

from ..db import observations as store

BASE = Path(__file__).parents[1]


def sha256(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def canonical_url(value):
    if not isinstance(value, str):
        return None
    p = urlsplit(value.strip())
    parts = p.path.strip("/").split("/")
    if (
        p.hostname not in ("fiverr.com", "www.fiverr.com")
        or p.username
        or p.password
        or len(parts) != 2
    ):
        return None
    if parts[0] in ("categories", "users", "search"):
        return None
    return "https://www.fiverr.com" + p.path


def gig(db, oid, path, raw, *, gid=None, url=None, title=None, username=None, packages=None):
    rid = store.identity(oid, path)
    seller = None
    if username:
        user = store.put_user(db, oid, path + ".user", username)
        seller = store.identity(oid, path + ".seller")
        db.execute(
            "INSERT INTO sellers VALUES(?,?,?,?,?)",
            (seller, oid, None, user, store.encode({"username": username})),
        )
    db.execute(
        "INSERT INTO gigs VALUES(?,?,?,?,?,?,?,?)",
        (
            rid,
            oid,
            str(gid) if gid is not None else None,
            seller,
            url,
            title,
            store.encode(packages) if packages is not None else None,
            store.encode(raw),
        ),
    )
    return rid


def setup(db, path, kind, description):
    path = Path(path).resolve()
    try:
        label = path.relative_to(BASE).as_posix()
    except ValueError:
        label = str(path)
    digest = sha256(path)
    sid = store.ensure_source(
        db,
        kind,
        label,
        name=label,
        locator=str(path),
        metadata={"file_sha256_at_registration": digest},
        provenance_description=description,
    )
    run_id = "import:" + store.identity(label, digest)
    store.ensure_run(
        db, run_id, sid, "import", {"file": label, "sha256": digest, "created_at": None}
    )
    return sid, run_id, digest


def import_analytical(path, database=store.DEFAULT_DATABASE, limit=None):
    path = Path(path)
    with (
        closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as src,
        store.connection(database) as db,
    ):
        src.row_factory = sqlite3.Row
        with db:
            sid, run_id, digest = setup(
                db,
                path,
                "external_dataset",
                "Локальный исторический архив из ранее консолидированной рабочей папки Fiverr. "
                "Импортируем сохранённые item_observation для анализа предложений и динамики; "
                "провайдер исходного HTTP не предполагается. Архив и аналитическая копия учитываются отдельными источниками. "
                "Точная история выбора исходных запросов не полностью записана; stream/origin сохранены в контексте.",
            )
        sql = """SELECT o.*,m.external_id FROM item_observation o JOIN market_item m ON m.id=o.item_id
               WHERE m.platform_id='fiverr' ORDER BY o.id"""
        if limit is not None:
            sql += " LIMIT " + str(int(limit))
        seen = added = 0
        for row in src.execute(sql):
            item = dict(row)
            raw_snapshot = item["snapshot_json"]
            snapshot = json.loads(raw_snapshot) if raw_snapshot else {}
            oid = "archive:" + store.identity(digest, "item_observation", item["id"])
            # Include the physical source in acquisition ID: equal archive copies remain separately attributable.
            oid = store.identity(run_id, oid)
            oid, new = store.append_observation(
                db,
                sid,
                "legacy_item_observation",
                item,
                observed_at=item["observed_at"],
                source_url=snapshot.get("url"),
                run_id=run_id,
                context={
                    "stream_id": item["stream_id"],
                    "origin_database": item["origin_database"],
                    "origin_table": item["origin_table"],
                    "origin_key": item["origin_key"],
                    "channel": item["channel"],
                    "raw_observation_id": item["raw_observation_id"],
                },
                acquisition_id=oid,
            )
            if new:
                gig(
                    db,
                    oid,
                    "gig",
                    snapshot,
                    gid=item["external_id"],
                    url=canonical_url(snapshot.get("url")),
                    title=snapshot.get("title"),
                    username=snapshot.get("seller_name"),
                    packages=snapshot.get("packages"),
                )
                added += 1
            seen += 1
            if seen % 2000 == 0:
                store.run_event(db, run_id, {"complete": False, "processed_rows": seen})
                db.commit()
                print(
                    json.dumps({"file": str(path), "processed": seen, "added": added}), flush=True
                )
        store.run_event(
            db, run_id, {"complete": limit is None, "processed_rows": seen, "limit": limit}
        )
        db.commit()
        return {
            "file": str(path),
            "source_id": sid,
            "run_id": run_id,
            "processed": seen,
            "added": added,
            "sha256": digest,
        }


def import_current(path, database=store.DEFAULT_DATABASE):
    path = Path(path)
    with (
        closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as src,
        store.connection(database) as db,
        db,
    ):
        src.row_factory = sqlite3.Row
        sid, run_id, digest = setup(
            db,
            path,
            "file_import",
            "Локальная current.sqlite с браузерными наблюдениями 25.09.2026 и обнаруженными ссылками. "
            "Импортируем исходные observation/discovery, чтобы сохранить прежние исследования и динамику. "
            "Объединённая таблица gig не выдаётся за историю отдельных получений; оригинальная база остаётся на диске.",
        )
        seen = added = 0
        for r in src.execute("SELECT * FROM observation ORDER BY id"):
            row = dict(r)
            payload = json.loads(row["payload_json"])
            oid, new = store.append_observation(
                db,
                sid,
                "legacy_browser_" + row["kind"],
                payload,
                observed_at=row["observed_at"],
                source_url=row["url"],
                run_id=run_id,
                context={
                    "original_observation_id": row["id"],
                    "source_method": row["source_method"],
                    "raw_sha256": row["raw_sha256"],
                },
                acquisition_id=store.identity(run_id, row["id"]),
            )
            if new:
                if row["kind"] == "gig":
                    gig(
                        db,
                        oid,
                        "gig",
                        payload,
                        url=canonical_url(row["url"]),
                        title=payload.get("title"),
                    )
                for i, d in enumerate(
                    src.execute(
                        "SELECT * FROM discovery WHERE observation_id=? ORDER BY gig_url",
                        (row["id"],),
                    )
                ):
                    data = dict(d)
                    gig(
                        db,
                        oid,
                        f"discovery[{i}]",
                        data,
                        url=canonical_url(data["gig_url"]),
                        title=data["link_text"],
                    )
                added += 1
            seen += 1
        store.run_event(db, run_id, {"complete": True, "processed_rows": seen})
        return {
            "file": str(path),
            "source_id": sid,
            "processed": seen,
            "added": added,
            "sha256": digest,
        }


GIG_DATASETS = {
    "muhammadadiltalay/fiverr-data-gigs",
    "kirilspiridonov/freelancers-offers-on-fiverr",
    "ourfuture/fiverr-gigs",
    "alihasnainch/data-scientist-on-fiverr",
    "altafk/datascience-services-on-fiverr",
    "aniketanilmali/fiverr-gig-details",
    "asarli/fiverr-freelancers-web-scraping-dataset",
}


def spreadsheet_rows(path, audit):
    if path.suffix.lower() == ".csv":
        with path.open(encoding=audit["encoding"], newline="") as f:
            reader = csv.reader(f, delimiter=audit.get("delimiter", ","))
            headers = next(reader)
            for i, values in enumerate(reader, 2):
                yield "csv", i, headers, values
    elif path.suffix.lower() == ".xlsx":
        import openpyxl

        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            for spec in audit["sheets"]:
                sheet = book[spec["sheet"]]
                start = spec.get("header_row_1_based", 1)
                rows = sheet.iter_rows(min_row=start, values_only=True)
                headers = list(next(rows))
                for i, values in enumerate(rows, start + 1):
                    yield sheet.title, i, headers, list(values)
        finally:
            book.close()


def import_kaggle(root=BASE / "kaggle-imports" / "20260930", database=store.DEFAULT_DATABASE):
    root = Path(root)
    audit = json.loads((root / "file-audit.json").read_text(encoding="utf-8"))
    reports = []
    for spec in audit:
        if spec["ref"] not in GIG_DATASETS or not spec["file"].lower().endswith((".csv", ".xlsx")):
            reports.append(
                {
                    "dataset": spec["ref"],
                    "file": spec["file"],
                    "status": "preserved_not_imported",
                    "reason": "Not a verified gig-row dataset or not a data table",
                }
            )
            continue
        path = root / "datasets" / spec["ref"].replace("/", "__") / "files" / spec["file"]
        with store.connection(database) as db, db:
            sid, run_id, digest = setup(
                db,
                path,
                "external_dataset",
                "Набор Kaggle "
                + spec["ref"]
                + " найден при заказанном пользователем поиске готовых баз Fiverr "
                "и скачан 30.09.2026. Импортируем строки предложений для расширения базы/исследования рынка. "
                "Дата обновления Kaggle не считается датой получения карточек; observed_at неизвестен. "
                "Исходная и очищенная версии сохраняются отдельно; истинность и актуальность всех строк не проверены.",
            )
            seen = added = 0
            for sheet, index, headers, values in spreadsheet_rows(path, spec):
                if all(v is None or v == "" for v in values):
                    continue
                raw = {
                    "headers": headers,
                    "values": values,
                }  # Preserve duplicate/blank column names losslessly.
                columns = {str(k).strip(): v for k, v in zip(headers, values) if k is not None}
                oid, new = store.append_observation(
                    db,
                    sid,
                    "kaggle_row",
                    raw,
                    observed_at=None,
                    source_url="https://www.kaggle.com/datasets/" + spec["ref"],
                    run_id=run_id,
                    context={"file_sha256": digest, "sheet": sheet, "row_1_based": index},
                    acquisition_id=store.identity(run_id, sheet, index),
                )
                if new:
                    url = next(
                        (
                            canonical_url(columns.get(k))
                            for k in ["Title_URL", "Gigs Link", "Link-href", "media href"]
                            if canonical_url(columns.get(k))
                        ),
                        None,
                    )
                    title = next(
                        (
                            columns[k]
                            for k in ["Title", "GIG TITLE", "GIG Title", "Link", "tittle", "name"]
                            if columns.get(k)
                        ),
                        None,
                    )
                    username = columns.get(
                        "USER NAME"
                    )  # Display names are not assumed to be usernames.
                    rid = gig(db, oid, "gig", raw, url=url, title=title, username=username)
                    for key, value in columns.items():
                        if (
                            isinstance(value, str)
                            and value.startswith("https://")
                            and (
                                "image" in key.lower()
                                or key in ("Artwork-src", "box-image-ratio src")
                            )
                        ):
                            scope = "seller_avatar" if "profile" in key.lower() else "gig_preview"
                            store.put_media(
                                db,
                                oid,
                                "media:" + key,
                                rid,
                                {"column": key, "value": value},
                                {key: value},
                                scope=scope,
                                kind="image",
                            )
                    added += 1
                seen += 1
            store.run_event(db, run_id, {"complete": True, "processed_rows": seen})
            reports.append(
                {
                    "dataset": spec["ref"],
                    "file": spec["file"],
                    "status": "imported",
                    "rows": seen,
                    "added": added,
                    "source_id": sid,
                }
            )
            print(json.dumps(reports[-1], ensure_ascii=True), flush=True)
    return reports


if __name__ == "__main__":
    import argparse

    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--database", type=Path, default=store.DEFAULT_DATABASE)
    ap.add_argument("--analytical", type=Path, action="append", default=[])
    ap.add_argument("--current", type=Path)
    ap.add_argument("--kaggle", type=Path)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--report", type=Path, required=True)
    args = ap.parse_args()
    result = []
    for path in args.analytical:
        result.append(import_analytical(path, args.database, args.limit))
    if args.current:
        result.append(import_current(args.current, args.database))
    if args.kaggle:
        result += import_kaggle(args.kaggle, args.database)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
