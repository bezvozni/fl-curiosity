"""Project filtered listing captures into positions and conservative coverage reports."""

import argparse
from contextlib import closing
import csv
import hashlib
import json
from pathlib import Path
import sqlite3
import time
from urllib.parse import parse_qs, urlsplit

from ...artifacts import read_json, run_lock, write_json
from ...model import ParseError
from .. import parser
from .campaign import validate_plan


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def request_identity(url, row):
    parts = urlsplit(url)
    query = parse_qs(parts.query, keep_blank_values=True)
    try:
        page = int(query.get("page", [""])[0])
    except ValueError:
        raise ParseError("fiverr_campaign_page_invalid") from None
    expected = {
        "page": [str(page)],
        "ref": [row["filter_name"] + ":" + row["filter_value"]],
        "filter": [row["sort"]],
    }
    if (
        parts.scheme != "https"
        or parts.netloc != "www.fiverr.com"
        or parts.path != row["category_path"]
        or parts.fragment
        or page < 1
        or query != expected
    ):
        raise ParseError("fiverr_campaign_request_mismatch")
    return page


def capture(body, url, row):
    """Use the canonical decoder/model; require the server to echo the selected context."""
    number = request_identity(url, row)
    page = parser.parse(body, url, "listing")
    data, _, _ = parser._decode(body)
    model = parser._listing_model(data, number)
    filters = data.get("activeFilters", model["attrs"].get("activeFilters"))
    expected = {row["filter_name"]: [row["filter_value"]]}
    if isinstance(filters, dict):
        filters = {
            key: value if isinstance(value, list) else [value] for key, value in filters.items()
        }
    sort = model["attrs"].get(
        "sortBy", (data.get("appData") or {}).get("sorting", {}).get("sortBy")
    )
    if filters != expected or sort != row["sort"]:
        raise ParseError("fiverr_campaign_response_context_mismatch")
    total = model["raw"].get("num_found", model["pagination"].get("total"))
    if type(total) is not int or total < 0:
        total = None
    next_pages = [r.url for r in page.followups if r.kind == "listing"]
    if len(next_pages) != int(model["has_more"]):
        raise ParseError("fiverr_campaign_next_page_invalid")
    if next_pages and request_identity(next_pages[0], row) != number + 1:
        raise ParseError("fiverr_campaign_next_page_invalid")
    return page, model, total, next_pages[0] if next_pages else None


class CampaignParser:
    """Check campaign responses before the existing queue commits them or their followups."""

    NAME = parser.NAME
    DOMAINS = parser.DOMAINS

    def __init__(self, plan):
        self.rows = {
            (r["category_path"], r["filter_name"] + ":" + r["filter_value"], r["sort"]): r
            for r in validate_plan(plan)["slices"]
        }

    def parse(self, body, url, kind="listing"):
        if kind != "listing":
            return parser.parse(body, url, kind)
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        row = self.rows.get(
            (parts.path, query.get("ref", [None])[0], query.get("filter", [None])[0])
        )
        if row is None:
            raise ParseError("fiverr_campaign_request_outside_plan")
        return capture(body, url, row)[0]


class RankingStore:
    """One writer over the existing queue; captures and independent passes keep their IDs."""

    def __init__(self, db, plan):
        self.db = db
        self.plan = validate_plan(plan)
        self.plan_json = encoded(self.plan)
        self.id = hashlib.sha256(self.plan_json.encode()).hexdigest()
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS fiverr_campaigns("
                "id TEXT PRIMARY KEY,plan_json TEXT NOT NULL,created_at REAL NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS fiverr_ranking_pages("
                "campaign_id TEXT NOT NULL REFERENCES fiverr_campaigns(id),"
                "task_id INTEGER NOT NULL REFERENCES tasks(id),"
                "run_id TEXT NOT NULL REFERENCES runs(id),page INTEGER NOT NULL,"
                "url TEXT NOT NULL,sha256 TEXT NOT NULL,fetched_at REAL NOT NULL,"
                "reported_total INTEGER,has_more INTEGER NOT NULL,next_url TEXT,"
                "hit_count INTEGER NOT NULL,PRIMARY KEY(campaign_id,task_id),"
                "UNIQUE(campaign_id,run_id,page))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS fiverr_ranking_hits("
                "campaign_id TEXT NOT NULL,task_id INTEGER NOT NULL,"
                "position_on_page INTEGER NOT NULL,gig_id TEXT NOT NULL,"
                "source_path TEXT NOT NULL,source_json TEXT NOT NULL,"
                "PRIMARY KEY(campaign_id,task_id,position_on_page),"
                "FOREIGN KEY(campaign_id,task_id) REFERENCES fiverr_ranking_pages)"
            )
            previous = db.execute(
                "SELECT plan_json FROM fiverr_campaigns WHERE id=?", (self.id,)
            ).fetchone()
            if previous is not None and previous[0] != self.plan_json:
                raise ValueError("campaign_identity_conflict")
            if previous is None:
                db.execute(
                    "INSERT INTO fiverr_campaigns VALUES(?,?,?)",
                    (self.id, self.plan_json, time.time()),
                )

    def passes(self, row):
        return self.db.execute(
            "SELECT id,started_at FROM runs WHERE platform='fiverr' "
            "AND source=? AND mode='live' ORDER BY started_at,rowid",
            (row["url"],),
        ).fetchall()

    def sync(self):
        added = 0
        for row in self.plan["slices"]:
            for run_id, _ in self.passes(row):
                captures = self.db.execute(
                    "SELECT t.id,t.url,r.body,r.sha256,r.fetched_at,p.sha256,p.url,p.fetched_at "
                    "FROM tasks t JOIN responses r ON r.task_id=t.id "
                    "LEFT JOIN fiverr_ranking_pages p ON p.campaign_id=? AND p.task_id=t.id "
                    "WHERE t.run_id=? AND t.kind='listing' AND t.status='done' "
                    "AND (p.task_id IS NULL OR r.sha256!=p.sha256 OR t.url!=p.url "
                    "OR r.fetched_at!=p.fetched_at) "
                    "ORDER BY t.id",
                    (self.id, run_id),
                ).fetchall()
                for (
                    task_id,
                    url,
                    body,
                    digest,
                    fetched,
                    old_digest,
                    old_url,
                    old_fetched,
                ) in captures:
                    if old_digest is not None:
                        if (digest, url, fetched) != (old_digest, old_url, old_fetched):
                            raise ValueError("ranking_saved_capture_changed")
                        continue
                    if hashlib.sha256(body).hexdigest() != digest:
                        raise ValueError("ranking_response_hash_mismatch")
                    _, model, total, next_url = capture(body, url, row)
                    number = request_identity(url, row)
                    with self.db:
                        if self.db.execute(
                            "SELECT 1 FROM fiverr_ranking_pages WHERE campaign_id=? "
                            "AND run_id=? AND page=?",
                            (self.id, run_id, number),
                        ).fetchone():
                            raise ValueError("ranking_page_identity_conflict")
                        self.db.execute(
                            "INSERT INTO fiverr_ranking_pages VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                self.id,
                                task_id,
                                run_id,
                                number,
                                url,
                                digest,
                                fetched,
                                total,
                                int(model["has_more"]),
                                next_url,
                                len(model["entries"]),
                            ),
                        )
                        self.db.executemany(
                            "INSERT INTO fiverr_ranking_hits VALUES(?,?,?,?,?,?)",
                            (
                                (
                                    self.id,
                                    task_id,
                                    e["position_on_page"],
                                    str(e["gig_id"]),
                                    e["source_path"],
                                    encoded(e["source"]),
                                )
                                for e in model["entries"]
                            ),
                        )
                    added += 1
        return added

    def pages(self, run_id):
        return self.db.execute(
            "SELECT task_id,page,url,sha256,fetched_at,reported_total,has_more,"
            "next_url,hit_count FROM fiverr_ranking_pages WHERE campaign_id=? "
            "AND run_id=? ORDER BY page",
            (self.id, run_id),
        ).fetchall()

    def chain(self, run_id, row):
        """Yield observed offsets only while every preceding native page is present."""
        expected, offset, previous_more = 1, 0, True
        for page in self.pages(run_id):
            continuous = offset is not None and previous_more and page[1] == expected
            if not continuous:
                offset = None
            yield page, offset
            if offset is not None:
                offset += page[8]
            expected = page[1] + 1
            previous_more = bool(page[6])

    def pass_report(self, row, run_id, started_at):
        pages = list(self.chain(run_id, row))
        states = dict(
            self.db.execute(
                "SELECT status,COUNT(*) FROM tasks WHERE run_id=? "
                "AND kind='listing' GROUP BY status",
                (run_id,),
            )
        )
        unique = self.db.execute(
            "SELECT COUNT(DISTINCT h.gig_id) FROM fiverr_ranking_hits h "
            "JOIN fiverr_ranking_pages p USING(campaign_id,task_id) "
            "WHERE p.campaign_id=? AND p.run_id=?",
            (self.id, run_id),
        ).fetchone()[0]
        totals = [page[5] for page, _ in pages]
        known = set(t for t in totals if t is not None)
        gap = bool(pages and (pages[0][0][1] != 1 or any(offset is None for _, offset in pages)))
        complete = bool(
            pages
            and not gap
            and not pages[-1][0][6]
            and states.get("done", 0) == len(pages)
            and not any(count for state, count in states.items() if state != "done")
        )
        if states.get("blocked"):
            chain_status = "blocked"
        elif states.get("failed"):
            chain_status = "failed"
        elif gap:
            chain_status = "page_gap"
        else:
            chain_status = "complete" if complete else ("incomplete" if pages else "not_started")
        coverage = "incomplete"
        if complete:
            if None in totals or not known:
                coverage = "total_unknown"
            elif len(known) > 1:
                coverage = "total_drift"
            else:
                total = next(iter(known))
                coverage = "less" if unique < total else ("greater" if unique > total else "equal")
        hits = sum(page[8] for page, _ in pages)
        return {
            "run_id": run_id,
            "started_at": started_at,
            "chain_status": chain_status,
            "coverage": coverage,
            "complete": complete,
            "unique_gigs": unique,
            "appearances": hits,
            "duplicate_appearances": hits - unique,
            "pages_saved": len(pages),
            "listing_tasks": states,
            "reported_first": totals[0] if totals else None,
            "reported_last": totals[-1] if totals else None,
            "reported_totals": totals,
            "total_drift": len(known) > 1,
            "unknown_total_pages": sum(t is None for t in totals),
            "first_fetched_at": pages[0][0][4] if pages else None,
            "last_fetched_at": pages[-1][0][4] if pages else None,
        }

    def report(self):
        slices = []
        for row in self.plan["slices"]:
            passes = [self.pass_report(row, rid, started) for rid, started in self.passes(row)]
            slices.append(
                {**row, "passes": passes, "status": "observed" if passes else "not_started"}
            )
        category_summary = []
        for category in self.plan["categories"]:
            selected = [s for s in slices if s["category_path"] == category]
            counts = {}
            for selection in selected:
                coverage = (
                    selection["passes"][-1]["coverage"] if selection["passes"] else "not_started"
                )
                counts[coverage] = counts.get(coverage, 0) + 1
            category_summary.append(
                {
                    "category_path": category,
                    "slice_count": len(selected),
                    "latest_pass_coverage": counts,
                }
            )
        return {
            "schema_version": 1,
            "campaign_id": self.id,
            "root": self.plan["root"],
            "categories": self.plan["categories"],
            "slices": slices,
            "category_summary": category_summary,
            "all_chains_finished": all(s["passes"] and s["passes"][-1]["complete"] for s in slices),
            "all_counts_match": all(
                s["passes"] and s["passes"][-1]["coverage"] == "equal" for s in slices
            ),
        }

    def export_positions(self, path):
        fields = (
            "campaign_id",
            "category_path",
            "filter_name",
            "filter_value",
            "sort",
            "run_id",
            "pass_started_at",
            "fetched_at",
            "task_id",
            "response_sha256",
            "page",
            "position_on_page",
            "observed_position",
            "gig_id",
            "title",
            "gig_url",
            "native_pos",
            "native_type",
            "source_path",
        )
        with Path(path).open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            for row in self.plan["slices"]:
                for run_id, started in self.passes(row):
                    for page, offset in self.chain(run_id, row):
                        hits = self.db.execute(
                            "SELECT position_on_page,gig_id,source_path,source_json "
                            "FROM fiverr_ranking_hits WHERE campaign_id=? AND task_id=? "
                            "ORDER BY position_on_page",
                            (self.id, page[0]),
                        )
                        for position, gid, source_path, source_json in hits:
                            source = json.loads(source_json)
                            writer.writerow(
                                {
                                    **{k: row[k] for k in fields if k in row},
                                    "campaign_id": self.id,
                                    "run_id": run_id,
                                    "pass_started_at": started,
                                    "fetched_at": page[4],
                                    "task_id": page[0],
                                    "response_sha256": page[3],
                                    "page": page[1],
                                    "position_on_page": position,
                                    "observed_position": (
                                        None if offset is None else offset + position
                                    ),
                                    "gig_id": gid,
                                    "title": source.get("title"),
                                    "gig_url": source.get("gig_url"),
                                    "native_pos": source.get("pos"),
                                    "native_type": source.get("type"),
                                    "source_path": source_path,
                                }
                            )


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--queue", type=Path, required=True)
    cli.add_argument("--manifest", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    cli.add_argument("--positions", type=Path)
    args = cli.parse_args(argv)
    with (
        run_lock(args.queue.resolve().parent / ".owner"),
        closing(sqlite3.connect(args.queue.resolve().as_uri() + "?mode=rw", uri=True)) as db,
    ):
        db.execute("PRAGMA foreign_keys=ON")
        store = RankingStore(db, read_json(args.manifest))
        store.sync()
        write_json(args.output, store.report())
        if args.positions:
            store.export_positions(args.positions)
    print(str(args.output.resolve()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
