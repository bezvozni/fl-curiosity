"""Commit parsed rows atomically; no website-specific extraction and no network."""

import argparse
from pathlib import Path
import sys
from ... import telemetry
from ..contracts import (
    absolute_path,
    VERSION,
    RAW,
    PARSED,
    require,
    read_json,
    emit,
    cli_error,
    identity,
    save_artifact,
    artifact_path,
)
from .tables import TABLE_COLUMNS
from . import observations as store


def insert_rows(db, oid, tables):
    if set(tables) != set(TABLE_COLUMNS):
        raise ValueError("invalid_tables")
    for name, columns in TABLE_COLUMNS.items():
        for row in tables[name]:
            if set(row) != set(columns) or row["observation_id"] != oid:
                raise ValueError("invalid_row_contract")
            db.execute(
                "INSERT INTO "
                + name
                + "("
                + ",".join(columns)
                + ") VALUES("
                + ",".join("?" for _ in columns)
                + ")",
                tuple(row[c] for c in columns),
            )


@telemetry.committed
def _save_gig(
    parsed, database=store.DEFAULT_DATABASE, *, source_id=None, run_id=None, context=None
):
    require(parsed, PARSED)
    raw = require(parsed["raw"], RAW)
    oid = parsed["acquisition_id"]
    gigs = parsed.get("tables", {}).get("gigs", [])
    if len(gigs) != 1 or gigs[0]["row_id"] != identity(oid, "gig"):
        raise ValueError("expected_one_gig")
    for key in ("acquisition_id", "url", "observed_at", "provider"):
        if raw.get(key) != parsed[key]:
            raise ValueError("raw_metadata_mismatch")
    with store.connection(database) as db, db:
        sid = (
            source_id
            if source_id is not None
            else store.ensure_source(db, "gig_url", parsed["url"], locator=parsed["url"])
        )
        oid, added = store.append_observation(
            db,
            sid,
            "gig_detail",
            raw["payload"],
            observed_at=parsed["observed_at"],
            source_url=parsed["url"],
            provider=parsed["provider"],
            run_id=run_id,
            context=context,
            acquisition_id=oid,
        )
        if added:
            insert_rows(db, oid, parsed["tables"])
        else:
            # A replay may not silently apply changed parsing to immutable rows.
            for name, columns in TABLE_COLUMNS.items():
                actual = [
                    dict(zip(columns, row))
                    for row in db.execute(
                        "SELECT " + ",".join(columns) + " FROM " + name + " WHERE observation_id=?",
                        (oid,),
                    )
                ]
                if sorted(actual, key=lambda r: r["row_id"]) != sorted(
                    parsed["tables"][name], key=lambda r: r["row_id"]
                ):
                    raise ValueError("parsed_replay_mismatch")
    return {
        "schema_version": VERSION,
        "kind": "fiverr.gig.saved",
        "ok": True,
        "database": str(absolute_path(database)),
        "observation_id": oid,
        "gig_row_id": identity(oid, "gig"),
        "source_id": sid,
        "run_id": run_id,
        "added": added,
    }


def save_gig(input_path, output_path, database=store.DEFAULT_DATABASE, **provenance):
    parsed = read_json(input_path)
    result = _save_gig(parsed, database, **provenance)
    # Saving again verifies the DB; it does not overwrite the first receipt's added flag.
    result.update(
        url=parsed["url"],
        observed_at=parsed["observed_at"],
        acquisition_id=parsed["acquisition_id"],
        gig_id=parsed["tables"]["gigs"][0]["gig_id"],
        parsed_file=str(absolute_path(input_path)),
    )
    path = artifact_path(output_path, result, "saved")
    if path.exists():
        prior = read_json(path)
        if {k: v for k, v in prior.items() if k != "added"} != {
            k: v for k, v in result.items() if k != "added"
        }:
            raise ValueError("receipt_mismatch")
        return path
    return save_artifact(output_path, result, "saved")


from ..contracts import file_cli_error


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--database", default=str(store.DEFAULT_DATABASE))
    args = ap.parse_args()
    try:
        print(str(save_gig(args.input, args.output, args.database)))
        return 0
    except Exception as exc:
        return file_cli_error("fiverr.gig.saved", exc, args.output)


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
