"""Card vs page discrepancies in the Upwork database (the job's first card vs its current page).

Read-only: the report opens the database with mode=ro and only selects. For every job that
has both a card and a page version it compares the terms; HTML is rendered with html.escape
only, never with unescaped database text.
"""

import argparse
import html
from pathlib import Path
import sqlite3

TERMS = ("contract_type", "budget_cents", "hourly_min_cents", "hourly_max_cents")
COMPARE = (
    "SELECT c.job_id, "
    + ", ".join(f"c.{field}" for field in TERMS)
    + ", "
    + ", ".join(f"j.{field}" for field in TERMS)
    + " FROM job_card c JOIN job_current j ON j.job_id=c.job_id"
    " WHERE j.version_id IS NOT NULL AND j.availability='available' ORDER BY c.job_id"
)


def _cell(value):
    return html.escape(str(value))


def discrepancies(db):
    """The jobs whose first card terms differ from their current page terms."""
    result = []
    for row in db.execute(COMPARE):
        card_terms = dict(zip(TERMS, row[1 : 1 + len(TERMS)]))
        page_terms = dict(zip(TERMS, row[1 + len(TERMS) :]))
        differences = {
            field: (card_terms[field], page_terms[field])
            for field in TERMS
            if card_terms[field] != page_terms[field]
        }
        if differences:
            result.append(
                {
                    "job_id": row[0],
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
    """The full HTML report for an Upwork database, opened read-only."""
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
