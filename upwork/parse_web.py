"""Offline parser of saved public Upwork web.open responses. No network or DB writes.

Every run creates a new output directory. Repeated job IDs become observations;
similar descriptions are flagged, never silently merged as one customer.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path

from .parser import price_mentions

VERSION = "1.1"
MONEY = r"\$\s*([\d,]+(?:\.\d+)?)"


def number(s):
    return float(s.replace(",", "")) if s is not None else None


def tool_text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and isinstance(value.get("content"), list):
        return "\n".join(v.get("text", "") for v in value["content"] if v.get("type") == "text")
    raise ValueError("Unsupported tool_result; need original text or MCP text content")


def clean_text(raw):
    text = re.sub(r"\bL\d+: ?", "", raw)
    text = re.sub(r"\ue200cite\ue202[^\u2020\ue201]*\u2020([^\ue201]*)\ue201", r"\1", text)
    return text.replace("\r\n", "\n")


def section(text, start, end):
    if start not in text:
        return ""
    return text.split(start, 1)[1].split(end, 1)[0].strip()


def labeled_int(text, label):
    match = re.search(re.escape(label) + r":\s*(\d+)\b", text, re.I)
    return int(match[1]) if match else None


def parse_snapshot(data, source_path=""):
    raw = tool_text(data["tool_result"])
    url = data["url"]
    uid = re.search(r"(?:~|%7[Ee])([A-Za-z0-9]+)", url)
    if not uid:
        raise ValueError("Missing stable job ID in source URL")
    if data.get("status") == "error":
        raise ValueError("Collector recorded a fetch error")
    # Web may return separated excerpts. An interior missing line can hide the
    # unit price while retaining all headings, so headings alone are insufficient.
    numbered_heading = re.search(r"\bL(\d+): # [^\n]+", raw)
    if not numbered_heading:
        raise ValueError("No source line numbers; completeness cannot be checked")
    region = raw[numbered_heading.start() :]
    end = re.search(r"\bL\d+:[^\n]*(?:Explore similar jobs|### How it works)", region)
    if end:
        region = region[: end.start()]
    line_ids = [int(n) for n in re.findall(r"\bL(\d+):", region)]
    if any(b != a + 1 for a, b in zip(line_ids, line_ids[1:])):
        raise ValueError("Non-contiguous source lines inside job; retrieve missing excerpt")
    text = clean_text(raw)
    match = re.search(r"(?m)^# (.+)$", text)
    if not match or "\nSummary\n" not in text[match.end() :]:
        raise ValueError("No complete job heading/Summary; challenge, error or partial response")
    body = text[match.start() :]
    if "##### Skills and Expertise" not in body or "##### About the client" not in body:
        raise ValueError("Incomplete page excerpt: required end sections missing")
    summary_and_card = section(body, "\nSummary\n", "##### Skills and Expertise")
    card_start = re.search(
        r"(?m)^\s*\*\s+(?:\$[\d,.]+\s*\n\s*Fixed-price|[^\n]{1,70}\n\s*Hourly\b)", summary_and_card
    )
    if not card_start:
        raise ValueError("Unknown card boundary; do not mix summary prices with card budget")
    description = summary_and_card[: card_start.start()].strip()
    card = summary_and_card[card_start.start() :]
    if len(description) < 40:
        raise ValueError("Description too short for a complete brief")
    fixed = re.search(MONEY + r"\s*\n\s*Fixed-price", card)
    hourly = re.search(MONEY + r"\s*[–—-]\s*" + MONEY + r"\s*\n\s*Hourly", card)
    model = "fixed" if fixed else "hourly" if re.search(r"(?m)^Hourly\s*$", card) else None
    activity = section(body, "##### Activity on this job", "##### About the client")
    client = section(body, "##### About the client", "Explore similar jobs")
    client = client.split("### How it works", 1)[0]
    proposals = re.search(r"Proposals:\s*([^\n]+)", activity)
    relative = re.search(r"(?m)^Posted ([^\n]+)", body)
    posted_title = re.search(r"posted ([A-Z][a-z]+ \d{1,2}, \d{4})", raw.lstrip().split("\n", 1)[0])
    title_date = None
    if posted_title:
        try:
            title_date = datetime.strptime(posted_title[1], "%B %d, %Y").date().isoformat()
        except ValueError:
            pass
    units, mentions = price_mentions(description)
    skills = section(body, "##### Skills and Expertise", "##### Activity on this job").split(
        "##### About the client", 1
    )[0]
    skill_list = [
        v.strip()
        for v in skills.splitlines()
        if v.strip() and v.strip() not in ("Mandatory skills", "Nice-to-have skills")
    ]
    total_spent = re.search(r"(\$[\d.,]+[KMB]?)\s+total spent", client, re.I)
    total_hires = re.search(r"(\d+) hires?\b", client)
    warnings = [
        "Search-index snapshot; retrieval date is not posting date or proof of an open vacancy",
        "No confirmed payment for this job",
        "Unknown currency where only a dollar symbol is displayed",
    ]
    if model == "fixed" and units:
        warnings.append(
            "Description contains a unit/period price; card budget is not automatically price per video"
        )
    if model == "hourly" and not hourly:
        warnings.append("Hourly contract, but numerical hourly range is absent")
    if "Activity on this job" not in body:
        warnings.append("Job activity unavailable")
    hints = {}
    rules = {
        "input_materials": r"provid|suppl|footage|assets|script|raw|transcript",
        "deliverables_scope": r"deliver|\b\d+\b.*(?:video|second|minute|reel)|format|resolution|1080|9:16",
        "deadline": r"deadline|turnaround|within|per week|weekly|schedule",
        "revisions": r"revis|feedback|approv",
        "tools_costs": r"credit|subscription|tools|software|licen",
    }
    sentences = re.split(r"(?<=[.!?])\s+|\n+", description)
    for key, pattern in rules.items():
        hints[key] = [s for s in sentences if re.search(pattern, s, re.I)][:6]
    return {
        "job_id": uid[1],
        "url": url.split("?", 1)[0],
        "title": match[1].strip(),
        "description": description,
        "contract_model": model,
        "card_budget": number(fixed[1]) if fixed else None,
        "hourly_min": number(hourly[1]) if hourly else None,
        "hourly_max": number(hourly[2]) if hourly else None,
        "card_currency": None,
        "card_display_symbol": "$" if "$" in card else None,
        "description_unit_prices": units,
        "description_money_evidence": mentions,
        "posted_relative_raw": relative[1] if relative else None,
        "date_in_source_title": title_date,
        "published_at": None,
        "proposals_raw": proposals[1].strip() if proposals else None,
        "job_hires": labeled_int(activity, "Hires"),
        "interviewing": labeled_int(activity, "Interviewing"),
        "invites_sent": labeled_int(activity, "Invites sent"),
        "client_total_hires": int(total_hires[1]) if total_hires else None,
        "client_total_spent_raw": total_spent[1] if total_spent else None,
        "job_payment_confirmed": False,
        "job_payment_amount": None,
        "skills": skill_list,
        "card_evidence": card,
        "activity_evidence": activity,
        "requirement_evidence_hints": hints,
        "semantic_review": "pending; keyword excerpts are not interpreted requirements",
        "warnings": warnings,
        "possibly_open": None,
        "independent_buyer_confirmed": False,
        "source_file": str(source_path),
        "retrieved_at_utc": data.get("retrieved_at_utc"),
        "retrieval_method": data.get("method"),
        "raw_sha256": hashlib.sha256(raw.encode()).hexdigest(),
        "parser_version": VERSION,
    }


def deduplicate(observations):
    jobs = {}
    for row in sorted(
        observations, key=lambda r: (r.get("retrieved_at_utc") or "", r["source_file"])
    ):
        jobs[row["job_id"]] = {**row}
    rows = list(jobs.values())
    for row in rows:
        row["observation_count"] = sum(r["job_id"] == row["job_id"] for r in observations)
        row["possible_repost_ids"] = []
    for i, a in enumerate(rows):
        norm_a = re.sub(r"\W+", " ", a["description"].lower()).strip()
        for b in rows[i + 1 :]:
            norm_b = re.sub(r"\W+", " ", b["description"].lower()).strip()
            if (
                len(norm_a) > 120
                and len(norm_b) > 120
                and SequenceMatcher(None, norm_a, norm_b, autojunk=False).ratio() >= 0.92
            ):
                a["possible_repost_ids"].append(b["job_id"])
                b["possible_repost_ids"].append(a["job_id"])
    return rows


def csv_value(v):
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        v = json.dumps(v, ensure_ascii=False)
    # Spreadsheet formula injection protection for untrusted job descriptions.
    if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + v
    return v


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--input", type=Path, action="append", required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    files = sorted({f.resolve() for d in args.input for f in d.glob("*.web.json")})
    if not files:
        p.error("No *.web.json snapshots; nothing written")
    args.output.mkdir(parents=True, exist_ok=False)
    observations, errors = [], []
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8-sig"))
            observations.append(parse_snapshot(d, f))
        except (KeyError, ValueError, TypeError) as e:
            errors.append({"source_file": str(f), "error": str(e)})
    jobs = deduplicate(observations)
    for name, rows in (("observations.jsonl", observations), ("jobs.jsonl", jobs)):
        (args.output / name).write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
        )
    columns = [
        "job_id",
        "title",
        "url",
        "contract_model",
        "card_budget",
        "card_currency",
        "card_display_symbol",
        "hourly_min",
        "hourly_max",
        "description_unit_prices",
        "description_money_evidence",
        "posted_relative_raw",
        "date_in_source_title",
        "proposals_raw",
        "job_hires",
        "interviewing",
        "client_total_hires",
        "client_total_spent_raw",
        "job_payment_confirmed",
        "job_payment_amount",
        "possible_repost_ids",
        "description",
        "source_file",
    ]
    with (args.output / "jobs.csv").open("w", encoding="utf-8-sig", newline="") as fp:
        w = csv.DictWriter(fp, fieldnames=columns)
        w.writeheader()
        w.writerows({k: csv_value(row.get(k)) for k in columns} for row in jobs)
    (args.output / "errors.json").write_text(
        json.dumps(errors, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report = {
        "parser_version": VERSION,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "source_files": len(files),
        "parsed_observations": len(observations),
        "unique_job_ids": len(jobs),
        "errors": len(errors),
        "paid_calls": 0,
        "collection_method": "public web retrieval by Codex; parser itself offline",
        "representative_sample": False,
        "complete_market_export": False,
        "confirmed_job_payments": 0,
    }
    (args.output / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
