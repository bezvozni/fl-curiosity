"""Project-owned HTTP worker IDs; no personal browser profiles are selected."""

from pathlib import Path

from ..paths import FREELANCEHUNT_DATA

ROOT = FREELANCEHUNT_DATA
MAX_WORKERS = 256


def select_profile(root=None, profile_id=None):
    number = 0 if profile_id is None else profile_id
    if type(number) is not int or not 0 <= number < MAX_WORKERS:
        raise ValueError("Expected worker ID from 0 to 255")
    return {"profile_id": number, "path": ROOT / "profiles" / str(number)}


def worker_ids(profile_ids=None, workers=None):
    if workers is not None and (type(workers) is not int or not 1 <= workers <= MAX_WORKERS):
        raise ValueError("Expected 1 to 256 workers")
    ids = (
        tuple(range(10 if workers is None else workers))
        if profile_ids is None
        else tuple(profile_ids)
    )
    if (
        not ids
        or len(ids) > MAX_WORKERS
        or len(set(ids)) != len(ids)
        or (workers is not None and len(ids) != workers)
    ):
        raise ValueError("Expected distinct worker IDs and a matching worker count")
    for number in ids:
        select_profile(profile_id=number)
    return ids
