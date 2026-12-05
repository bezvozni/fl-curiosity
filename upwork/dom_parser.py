"""Offline DOM adapter and durable content-addressed observation catalogue.

All pure normalization is imported from the canonical parser; no acquisition.
"""

import argparse
import hashlib
import gzip
import html
import json
from pathlib import Path
import re
import sqlite3
from .parser import (
    DOM_VERSION as VERSION,
    MONEY,
    job_id,
    num,
    match,
    money_display,
    terms,
    client_fields,
    section_between,
    price_mentions,
    parse_dom_detail as parse_detail,
    parse_dom_card as parse_card,
)


def load(path):
    path = Path(path)
    return json.loads(
        gzip.decompress(path.read_bytes()).decode("utf-8-sig")
        if path.suffix == ".gz"
        else path.read_text(encoding="utf-8-sig")
    )


def provenance(data, source, pointer, digest):
    return dict(
        method=data.get("method", "unknown_dom"),
        observed_at=data.get("observed_at"),
        source_file=str(Path(source).resolve()),
        source_sha256=digest,
        pointer=pointer,
    )


class Catalogue:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS observations (id TEXT PRIMARY KEY, job_id TEXT NOT NULL, kind TEXT NOT NULL, observed_at TEXT, payload TEXT NOT NULL)"
        )

    def add(self, kind, row, prov, context=None):
        payload = dict(row, provenance=prov, search_context=context)
        # One raw source section is one observation; identical reimport is a no-op.
        ident = hashlib.sha256((prov["source_sha256"] + "|" + prov["pointer"]).encode()).hexdigest()
        # Normalization is derived and can be refreshed; raw identity never changes.
        self.db.execute(
            "INSERT INTO observations VALUES (?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload",
            (
                ident,
                row["job_id"],
                kind,
                prov["observed_at"],
                json.dumps(payload, ensure_ascii=False),
            ),
        )

    def import_run(self, run):
        run = Path(run)
        qfile = run / "queue.json"
        q = load(qfile)
        digest = hashlib.sha256(qfile.read_bytes()).hexdigest()
        context = {k: q.get(k) for k in ("query", "sort", "search_url", "started_at")}
        search = load(run / q["search_raw_file"]) if q.get("search_raw_file") else None
        if search:
            cardfile = run / q["search_raw_file"]
            digest = hashlib.sha256(cardfile.read_bytes()).hexdigest()
            cards = search["cards"]
            cardtime = search["observed_at"]
        else:
            # Original queue captures card acquisition at run start, not detail capture time.
            cardfile = qfile
            cards = q["items"]
            cardtime = q["started_at"]
        with self.db:
            for i, c in enumerate(cards):
                self.add(
                    "card",
                    parse_card(c),
                    provenance(
                        {"observed_at": cardtime},
                        cardfile,
                        f"cards/{i}" if search else f"items/{i}",
                        digest,
                    ),
                    context,
                )
            for item in q["items"]:
                if item.get("status") != "captured":
                    continue
                f = run / item["raw_file"]
                d = load(f)
                if job_id(d["job_id"]) != job_id(item["job_id"]):
                    raise ValueError("Queue/raw identity mismatch")
                self.add(
                    "detail",
                    parse_detail(d),
                    provenance(d, f, "main_text", hashlib.sha256(f.read_bytes()).hexdigest()),
                    context,
                )

    def jobs(self):
        jobs = {}
        for ident, jid, kind, at, payload in self.db.execute(
            "SELECT * FROM observations ORDER BY observed_at,id"
        ):
            job = jobs.setdefault(jid, dict(job_id=jid, observations=[], conflicts=[]))
            job["observations"].append(dict(observation_id=ident, kind=kind, **json.loads(payload)))
        for job in jobs.values():
            obs = job["observations"]
            details = [o for o in obs if o["kind"] == "detail"]
            cards = [o for o in obs if o["kind"] == "card"]
            job["latest_detail"] = details[-1] if details else None
            job["latest_card"] = cards[-1] if cards else None
            # Values retain source IDs; differences are observations, not claims of site error.
            for field in ("current_terms", "client", "posted_relative_raw"):
                keys = (
                    ("model", "budget", "hourly_min", "hourly_max")
                    if field == "current_terms"
                    else (
                        ("rating", "total_spent", "payment_verified")
                        if field == "client"
                        else (None,)
                    )
                )
                for key in keys:
                    values = []
                    for o in obs:
                        val = o[field].get(key) if key else o[field]
                        if val is not None:
                            values.append(dict(observation_id=o["observation_id"], value=val))
                    if len({json.dumps(v["value"], sort_keys=True) for v in values}) > 1:
                        job["conflicts"].append(
                            dict(field=field + ("." + key if key else ""), values=values)
                        )
            for o in details:
                for unit in o["description_unit_prices"]:
                    if (
                        unit["unit_raw"].lower().rstrip("s") == "hour"
                        and o["current_terms"]["model"] == "hourly"
                        and o["current_terms"]["hourly_min"] is not None
                        and (unit["amount_min"], unit["amount_max"])
                        != (o["current_terms"]["hourly_min"], o["current_terms"]["hourly_max"])
                    ):
                        job["conflicts"].append(
                            dict(
                                field="description_hourly_vs_structured",
                                observation_id=o["observation_id"],
                                structured=o["current_terms"],
                                description=unit,
                            )
                        )
        return list(jobs.values())

    def import_crawl(self, run):
        run = Path(run)
        failures = []
        # Raw files are the recovery log, including snapshots before queue commit.
        for f in sorted(
            f for f in (run / "raw").glob("*.json*") if f.name.endswith((".json", ".json.gz"))
        ):
            digest = hashlib.sha256(f.read_bytes()).hexdigest()
            if f.name.split(".")[0] != digest:
                failures.append(dict(source_file=str(f), error="Raw integrity failure"))
                continue
            d = load(f)
            try:
                with self.db:
                    if d.get("kind") == "search":
                        context = {k: d.get(k) for k in ("route_id", "page", "url", "observed_at")}
                        for i, c in enumerate(d["cards"]):
                            self.add(
                                "card",
                                parse_card(c),
                                provenance(d, f, f"cards/{i}", digest),
                                context,
                            )
                    elif d.get("kind") == "detail":
                        self.add("detail", parse_detail(d), provenance(d, f, "main_text", digest))
            except (ValueError, KeyError, TypeError) as e:
                failures.append(dict(source_file=str(f), error=str(e)))
        (run / "normalization-errors.json").write_text(
            json.dumps(failures, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return failures

    def export(self, out):
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        jobs = self.jobs()
        (out / "jobs.json").write_text(
            json.dumps(jobs, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (out / "known-ids.json").write_text(
            json.dumps([j["job_id"] for j in jobs if j["latest_detail"]]), encoding="utf-8"
        )
        sections = []
        esc = lambda v: html.escape(str(v))
        for j in jobs:
            row = j["latest_detail"] or j["latest_card"]
            sections.append(
                "<article><h2>"
                + esc(row["title"])
                + "</h2><p>"
                + esc(j["job_id"])
                + " · "
                + ("details captured" if j["latest_detail"] else "card only")
                + '</p><p><a href="https://www.upwork.com/jobs/'
                + esc(j["job_id"])
                + '/">Open job</a></p><h3>Current advertised terms</h3><pre>'
                + esc(json.dumps(row["current_terms"], ensure_ascii=False, indent=2))
                + '</pre><h3>Description</h3><p class="brief">'
                + esc(row.get("description") or "See source card")
                + "</p><details><summary>Conflicts ("
                + str(len(j["conflicts"]))
                + ")</summary><pre>"
                + esc(json.dumps(j["conflicts"], ensure_ascii=False, indent=2))
                + "</pre></details><details><summary>All observations, provenance and client history</summary><pre>"
                + esc(json.dumps(j["observations"], ensure_ascii=False, indent=2))
                + "</pre></details></article>"
            )
        (out / "index.html").write_text(
            '<!doctype html><meta charset="utf-8"><title>Upwork observed jobs</title><style>body{font:16px system-ui;max-width:1000px;margin:30px auto;background:#f5f6f7;color:#152525}article{background:white;padding:24px;margin:20px 0;border-radius:12px}pre,.brief{white-space:pre-wrap;overflow-wrap:anywhere}summary{cursor:pointer;padding:12px}input{padding:12px;width:90%}</style><h1>Upwork: observed demand</h1><p>'
            + str(len(jobs))
            + ' IDs. Advertised budgets are not earnings. Client history is separate; visible history may be incomplete. Dollar currency code is unknown unless explicit. This small sample is not representative.</p><input id="filter" placeholder="Filter title or description"><main>'
            + "".join(sections)
            + '</main><script>document.querySelector("#filter").addEventListener("input",e=>document.querySelectorAll("article").forEach(a=>a.hidden=!a.textContent.toLowerCase().includes(e.target.value.toLowerCase())))</script>',
            encoding="utf-8",
        )
        return dict(
            jobs=len(jobs),
            details=sum(j["latest_detail"] is not None for j in jobs),
            observations=sum(len(j["observations"]) for j in jobs),
            conflicts=sum(len(j["conflicts"]) for j in jobs),
        )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    from ..paths import UPWORK_CATALOGUE_DB

    p.add_argument("--db", default=str(UPWORK_CATALOGUE_DB))
    p.add_argument("--import-run", action="append", default=[])
    p.add_argument("--export", default="data/view")
    a = p.parse_args()
    c = Catalogue(a.db)
    for run in a.import_run:
        c.import_run(run)
    print(json.dumps(c.export(a.export)))


if __name__ == "__main__":
    main()
