"""Sources and external records for append-only observations."""

from .fiverr_observations import ensure_source, append_observation, identity, encode


def record_external_gig(
    db,
    source_id,
    gig_id,
    record_key,
    payload,
    *,
    observed_at=None,
    provider=None,
    locator=None,
    context=None,
):
    if not isinstance(record_key, str) or not record_key:
        raise ValueError("Dataset version/batch and row key are required")
    oid, added = append_observation(
        db,
        source_id,
        "external_record",
        payload,
        observed_at=observed_at,
        source_url=locator,
        provider=provider,
        context={
            **(context or {}),
            "record_key": record_key,
            "gig_id": str(gig_id) if gig_id is not None else None,
        },
        acquisition_id="external:" + identity(source_id, record_key),
    )
    if added:
        db.execute(
            "INSERT INTO gigs VALUES(?,?,?,?,?,?,?,?)",
            (
                identity(oid, "gig"),
                oid,
                str(gig_id) if gig_id is not None else None,
                None,
                payload.get("details_url") if isinstance(payload, dict) else None,
                payload.get("title") if isinstance(payload, dict) else None,
                None,
                encode(payload),
            ),
        )
    return oid
