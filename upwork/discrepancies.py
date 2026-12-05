"""Card vs page discrepancies in the v2 database (job_card_snapshots vs job_snapshots).

Read-only: the report opens the database with mode=ro and only selects. For every job id that
has both a card snapshot and a page snapshot it compares the latest terms; HTML is rendered
with html.escape only, never with unescaped database text.
"""

import argparse
import html
import json
from pathlib import Path
import sqlite3

TERMS = ("contract_model", "budget", "hourly_min", "hourly_max")


def _latest(db, table, job_id):
    row = db.execute(
        f"SELECT data_json FROM {table} WHERE job_id=? ORDER BY observed_at DESC LIMIT 1",
        (job_id,),
    ).fetchone()
    return json.loads(row[0]) if row else None


def _terms(snapshot):
    return {field: snapshot.get(field) for field in TERMS}


def _cell(value):
    return html.escape(str(value))


def discrepancies(db):
    """The job ids whose latest card terms differ from their latest page terms."""
    ids = [
        row[0]
        for row in db.execute(
            "SELECT job_id FROM job_card_snapshots INTERSECT "
            "SELECT job_id FROM job_snapshots ORDER BY job_id"
        )
    ]
    result = []
    for job_id in ids:
        card = _latest(db, "job_card_snapshots", job_id)
        page = _latest(db, "job_snapshots", job_id)
        card_terms = _terms(card)
        page_terms = _terms(page)
        differences = {
            field: (card_terms[field], page_terms[field])
            for field in TERMS
            if card_terms[field] != page_terms[field]
        }
        if differences:
            result.append(
                {
                    "job_id": job_id,
                    "card": card_terms,
                    "page": page_terms,
                    "differences": differences,
                }
            )
    return result


def render_html(rows):
    """HTML listing every discrepancy; all database text passes through html.escape."""
    parts = [
        '<!doctype html><meta charset="utf-8"><title>Upwork card/page discrepancies</title>',
        "<style>body{font:16px system-ui;max-width:900px;margin:30px auto}table{border-collapse:collapse}"
        "td,th{border:1px solid #ccc;padding:4px 8px}</style>",
        "<h1>Upwork: card vs page discrepancies</h1>",
    ]
    if not rows:
        parts.append("<p>No discrepancies.</p>")
        return "".join(parts)
    for row in rows:
        parts.append("<article><h2>" + _cell(row["job_id"]) + "</h2><table>")
        for field in TERMS:
            if field not in row["differences"]:
                continue
            card, page = row["differences"][field]
            parts.append(
                "<tr><th>"
                + _cell(field)
                + "</th><td>card "
                + _cell(card)
                + "</td><td>page "
                + _cell(page)
                + "</td></tr>"
            )
        parts.append("</table></article>")
    return "".join(parts)


def report(database):
    """The full HTML report for a v2 database, opened read-only."""
    database = Path(database)
    db = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
    try:
        return render_html(discrepancies(db))
    finally:
        db.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    args = parser.parse_args(argv)
    print(report(args.database))


if __name__ == "__main__":
    main()
