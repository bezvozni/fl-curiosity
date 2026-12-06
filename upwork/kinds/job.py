"""Job page (/jobs/~id): the job, its terms, the client block and the page's server state.

Parsing is parser.parse(..., "detail"): JSON-LD JobPosting, the visible main text and the
server (Nuxt) job details. A page that says the job is no longer available, or that it is
private, is kept as such: the job row records it, its earlier data stays.
"""

from ...model import ParseError
from ...snapshots import content_hash, encode
from .. import parser
from ..db.core import snapshot
from ...kind import Kind

UPSERT_JOB = """
INSERT INTO jobs(job_id,url,title,description,published_at,contract_model,budget,hourly_min,
    hourly_max,data_json,content_hash,availability,first_seen_at,detail_observed_at,last_seen_at)
VALUES(:job_id,:url,:title,:description,:published_at,:contract_model,:budget,:hourly_min,
    :hourly_max,:data_json,:content_hash,'available',:observed_at,:observed_at,:observed_at)
ON CONFLICT(job_id) DO UPDATE SET
    url=excluded.url,
    title=CASE WHEN coalesce(jobs.detail_observed_at,'') > excluded.detail_observed_at
        THEN jobs.title ELSE excluded.title END,
    description=CASE WHEN coalesce(jobs.detail_observed_at,'') > excluded.detail_observed_at
        THEN jobs.description ELSE excluded.description END,
    published_at=coalesce(excluded.published_at, jobs.published_at),
    contract_model=coalesce(excluded.contract_model, jobs.contract_model),
    budget=coalesce(excluded.budget, jobs.budget),
    hourly_min=coalesce(excluded.hourly_min, jobs.hourly_min),
    hourly_max=coalesce(excluded.hourly_max, jobs.hourly_max),
    data_json=CASE WHEN coalesce(jobs.detail_observed_at,'') > excluded.detail_observed_at
        THEN jobs.data_json ELSE excluded.data_json END,
    content_hash=CASE WHEN coalesce(jobs.detail_observed_at,'') > excluded.detail_observed_at
        THEN jobs.content_hash ELSE excluded.content_hash END,
    availability=CASE WHEN coalesce(jobs.detail_observed_at,'') > excluded.detail_observed_at
        THEN jobs.availability ELSE 'available' END,
    detail_observed_at=max(coalesce(jobs.detail_observed_at,''), excluded.detail_observed_at),
    first_seen_at=min(jobs.first_seen_at, excluded.first_seen_at),
    last_seen_at=max(jobs.last_seen_at, excluded.last_seen_at)
"""

# The job's page is gone or private: keep the earlier data, record what the page says now.
MARK_UNAVAILABLE = """
INSERT INTO jobs(job_id,url,availability,first_seen_at,detail_observed_at,last_seen_at)
VALUES(:job_id,:url,:availability,:observed_at,:observed_at,:observed_at)
ON CONFLICT(job_id) DO UPDATE SET
    availability=CASE WHEN coalesce(jobs.detail_observed_at,'') > excluded.detail_observed_at
        THEN jobs.availability ELSE excluded.availability END,
    detail_observed_at=max(coalesce(jobs.detail_observed_at,''), excluded.detail_observed_at),
    first_seen_at=min(jobs.first_seen_at, excluded.first_seen_at),
    last_seen_at=max(jobs.last_seen_at, excluded.last_seen_at)
"""

GONE = {parser.JOB_UNAVAILABLE: "no_longer_available", parser.JOB_PRIVATE: "private"}


def matches(url):
    try:
        parser.job_link(url)
    except ParseError:
        return False
    return True


def parse(body, url):
    job_id, address = parser.job_link(url)
    try:
        page = parser.parse(body, url, "detail")
    except ParseError as error:
        if str(error) in GONE:
            return {"job_id": job_id, "url": address, "availability": GONE[str(error)]}
        raise
    record = page.records[0]
    terms = record.data.get("current_terms") or {}
    return {
        "job_id": record.id,
        "url": record.url,
        "availability": "available",
        "title": record.title,
        "description": record.description,
        "published_at": record.published_at,
        "contract_model": terms.get("model"),
        "budget": terms.get("budget"),
        "hourly_min": terms.get("hourly_min"),
        "hourly_max": terms.get("hourly_max"),
        "data": record.data,
    }


def save(db, data, observed_at):
    if data["availability"] != "available":
        db.execute(MARK_UNAVAILABLE, dict(data, observed_at=observed_at))
        return {"jobs": 1}
    content = {key: value for key, value in data.items() if key != "availability"}
    row = dict(content, data_json=encode(content), content_hash=content_hash(content))
    db.execute(UPSERT_JOB, dict(row, observed_at=observed_at))
    added = snapshot(db, "job", data["job_id"], content, observed_at)
    return {"jobs": 1, "job_snapshots": int(added)}


def complete(data):
    """Unavailable pages are complete; a job page with its contract terms read is complete.

    Client history, applicant identities and attachments are never expanded over HTTP, so
    "complete" means the page itself was read, not every linked fact.
    """
    if data["availability"] != "available":
        return True
    return bool(data["data"].get("detail_complete")) and data["contract_model"] is not None


KIND = Kind(
    kind="job",
    task="detail",
    matches=matches,
    parse=parse,
    save=save,
    leads_to=lambda data: [],
    complete=complete,
)
