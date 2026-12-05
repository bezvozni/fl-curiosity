"""Gig detail relational projection and file-stage CLI; no network or database access."""

import argparse
import sys as _sys
from copy import deepcopy
from urllib.parse import urlsplit

from ..contracts import (
    VERSION,
    RAW,
    PARSED,
    identity,
    require,
    read_json,
    artifact_path,
    run_lock,
    write_json,
    file_cli_error,
)
from ..db.tables import TABLE_COLUMNS
from ..parsing.page import GIG_PARSER_VERSION, _detail_model, _encode, _identifier


def build_rows(payload, url, oid, *, parser_version=GIG_PARSER_VERSION):
    """Project the canonical detail model to immutable v6 rows without IO."""
    if type(parser_version) is not int or parser_version not in (1, 2, GIG_PARSER_VERSION):
        raise ValueError("unsupported_parser_version")
    # Only historical artifact replay uses v1's declared rating aliases.
    keys = ("value", "score") if parser_version == 1 else ("value", "score", "rating")
    model = _detail_model(
        payload, url, full=True, rating_keys=keys, include_portfolio=parser_version >= 3
    )
    if not isinstance(oid, str) or not oid:
        raise ValueError("invalid_acquisition_id")
    rows = {table: [] for table in TABLE_COLUMNS}

    def add(table, *values):
        row = dict(zip(TABLE_COLUMNS[table], values))
        if len(values) != len(TABLE_COLUMNS[table]):
            raise ValueError("invalid_row_contract")
        rows[table].append(row)
        return row["row_id"]

    def user(path, username, platform_id=None):
        if username is None and platform_id is None:
            return None
        if username is not None and not isinstance(username, str):
            raise ValueError("invalid_username")
        if platform_id is not None:
            platform_id = _identifier(platform_id, "user_id")
        return add(
            "users",
            identity(oid, path),
            oid,
            platform_id,
            username,
            _encode({"username": username, "platform_user_id": platform_id}),
        )

    sid = model["seller_id"]
    gid = model["id"]
    username = model["username"]
    username = username if username is not None else urlsplit(url).path.strip("/").split("/")[0]
    uid = user("seller.user", username, sid)
    seller_row = add(
        "sellers",
        identity(oid, "seller"),
        oid,
        sid,
        uid,
        _encode({"seller_id": sid, "username": username}),
    )
    gig_row = add(
        "gigs",
        identity(oid, "gig"),
        oid,
        gid,
        seller_row,
        url,
        model["title"],
        _encode(payload["packages"]) if payload.get("packages") is not None else None,
        _encode(payload),
    )
    parent = None
    general = payload["general"]
    for category in model["projection"]["categories"]:
        key = category["role"]
        label = {
            "categoryId": "categoryName",
            "subCategoryId": "subCategoryName",
            "nestedSubCategoryId": "nestedSubCategoryName",
        }[key]
        role = {
            "categoryId": "category_id",
            "subCategoryId": "sub_category_id",
            "nestedSubCategoryId": "nested_sub_category_id",
        }[key]
        cat = add(
            "categories",
            identity(oid, "category", role),
            oid,
            category["id"],
            parent,
            category["name"],
            _encode({key: general[key], label: category["name"]}),
        )
        add("gig_categories", identity(cat, "link"), oid, gig_row, cat, role)
        parent = cat
    for index, review in enumerate(model["reviews"]):
        native = review["source"]
        rid = native.get("id")
        if type(rid) not in (str, int) or not str(rid):
            raise ValueError("missing_review_id")
        path = f"reviews[{index}]"
        author = user(path + ".author", review["author"], native.get("user_id"))
        add(
            "reviews",
            identity(oid, path),
            oid,
            str(rid),
            gig_row,
            author,
            review["rating"],
            review["created_at"],
            _encode(native),
        )
    for index, media in enumerate(model["media"]):
        mid = add(
            "media",
            identity(oid, media.get("identity_path", f"gallery[{index}]")),
            oid,
            gig_row,
            media["position"],
            media["scope"],
            media["kind"],
            _encode(media["source"]),
        )
        for ref in media["references"]:
            field = ref["source_path"]
            if "identity_path" not in media and field.split(".")[0].split("[")[0] not in (
                "src",
                "thumbnail",
                "videoSrc",
                "stream_url",
                "media",
            ):
                continue
            add(
                "media_links",
                identity(mid, field),
                oid,
                mid,
                ref["url"],
                field,
                int(ref["requires_resolution"]),
            )
    return rows


def _parse_gig(raw, *, parser_version=GIG_PARSER_VERSION):
    require(raw, RAW)
    return {
        "schema_version": VERSION,
        "kind": PARSED,
        "ok": True,
        **{key: raw[key] for key in ("acquisition_id", "url", "observed_at", "provider")},
        "parser_version": parser_version,
        "raw": deepcopy(raw),
        "tables": build_rows(
            raw.get("payload"), raw["url"], raw["acquisition_id"], parser_version=parser_version
        ),
    }


def parse_gig(input_path, output_path):
    """Read one raw capture and return its immutable, identified parsed filename."""
    raw = require(read_json(input_path), RAW)
    path = artifact_path(output_path, raw, "parsed")
    for _ in range(2):
        prior = read_json(path) if path.exists() else None
        expected = _parse_gig(
            raw, **({"parser_version": prior.get("parser_version")} if prior else {})
        )
        with run_lock(path.parent / ".artifact-write", wait_seconds=30):
            if path.exists():
                current = read_json(path)
                if current.get("parser_version") != expected.get("parser_version"):
                    # A historical v1 artifact may have appeared during independent parsing.
                    # Recompute its compatible projection outside the publication lock.
                    continue
                if current != expected:
                    raise ValueError("artifact_already_exists_with_different_data")
            else:
                write_json(path, expected)
            return path
    raise ValueError("artifact_changed_during_parse")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    try:
        print(str(parse_gig(args.input, args.output)))
        return 0
    except Exception as exc:
        return file_cli_error(PARSED, exc, args.output)


if __name__ == "__main__":
    _sys.stdin.reconfigure(encoding="utf-8")
    _sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
