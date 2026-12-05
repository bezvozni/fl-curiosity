import sys
import tempfile
from pathlib import Path
from contextlib import contextmanager
from unittest.mock import patch
from fl_curiosity.freelancehunt.legacy import backfill_profiles as module


def check():
    missing = {"employer": ["e"], "freelancer": ["f"]}
    calls = []

    @contextmanager
    def pool(**options):
        assert options["headless"] is True

        def run(jobs):
            for job in jobs:
                calls.append(job["target"])
                if job["target"] == "e" and calls.count("e") == 1:
                    yield {
                        "profile_id": 0,
                        "job": job,
                        "error": "RuntimeError",
                        "message": "controlled",
                    }
                else:
                    yield {
                        "profile_id": 0,
                        "job": job,
                        "data": {"kind": job["kind"], "url": job["target"]},
                    }

        yield run

    def pending(db, kind):
        return [{"kind": kind, "target": url} for url in missing[kind]]

    def save(data, db):
        missing[data["kind"]].remove(data["url"])
        return 1

    with (
        tempfile.TemporaryDirectory() as tmp,
        patch.object(module, "FOLDER", Path(tmp)),
        patch.object(module, "available_profiles", return_value=([0], [])),
        patch.object(module, "shot_pool", side_effect=pool),
        patch.object(module, "pending_entities", side_effect=pending),
        patch.object(module, "save_employer", side_effect=save),
        patch.object(module, "save_freelancer", side_effect=save),
    ):
        state = module.backfill(workers=1)
        assert calls == ["e", "f", "e"]
        assert state["complete"] and not state["running"]
        assert state["remaining"] == {"employer": 0, "freelancer": 0}
        assert len(list(Path(tmp).glob("pass-*.json"))) == 2
    print(
        "PASS: global backfill, per-entity failure isolation, second pass retries only missing, headless forwarded, completion persisted"
    )


if __name__ == "__main__":
    check()
