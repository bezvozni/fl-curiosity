"""Job page (/jobs/~id): the job, its terms, the client block and the page's server state.

Parsing is parser.parse(..., "detail"): JSON-LD JobPosting, the visible main text and the
server (Nuxt) job details. A page that says the job is no longer available, or that it is
private, is a version of its own ({"availability": ...}); the earlier versions stay.
"""

from ...model import ParseError
from .. import parser
from ..db.core import saving
from ...kind import Kind
from ...results import Seen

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


def records(data):
    if data["availability"] != "available":
        return [
            Seen("job", data["job_id"], {"url": data["url"], "availability": data["availability"]})
        ]
    return [Seen("job", data["job_id"], data)]


save = saving(records)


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
