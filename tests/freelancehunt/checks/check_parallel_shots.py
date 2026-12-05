import sys
import threading
import time
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from contextlib import contextmanager
from unittest.mock import patch
from fl_curiosity.freelancehunt.internals.pool import parallel_shots


def check_parallel():
    barrier = threading.Barrier(10, timeout=10)
    opened, closed, assignments = {}, {}, {}

    @contextmanager
    def session(*, profile_id):
        owner = threading.get_ident()
        opened[profile_id] = owner
        barrier.wait()

        def collect(target):
            assert threading.get_ident() == owner
            job = target[0]
            url = job["url"] if isinstance(job, dict) else job
            identity = int(url.rsplit("/", 1)[1].split(".")[0])
            assignments[identity] = profile_id
            if identity == 13:
                raise ValueError("Controlled project failure")
            return [{"project_id": identity, "url": url}]

        try:
            yield collect
        finally:
            closed[profile_id] = threading.get_ident()

    jobs = [
        {"url": f"https://freelancehunt.com/project/test/{i}.html", "category_ids": [192]}
        for i in range(1, 26)
    ]
    with (
        patch("fl_curiosity.freelancehunt.internals.pool.select_profile", return_value={}),
        patch("fl_curiosity.freelancehunt.internals.pool.shot_session", side_effect=session),
    ):
        result = list(parallel_shots(jobs + [jobs[0]], profile_ids=tuple(range(10))))
    assert len(result) == 25
    assert len(set(opened.values())) == 10 and opened == closed
    assert all(assignments[i] == i - 1 for i in range(1, 11))
    assert set(assignments) == set(range(1, 26))
    assert all(owner in opened for owner in assignments.values())
    assert len([r for r in result if "data" in r]) == 24
    assert [r["url"] for r in result if "error" in r] == [jobs[12]["url"]]
    with patch("fl_curiosity.freelancehunt.internals.pool.shot_session") as mocked:
        try:
            list(parallel_shots(jobs, profile_ids=(0, 0)))
        except ValueError:
            pass
        else:
            raise AssertionError("Duplicate profile accepted")
        mocked.assert_not_called()
    print(
        "PASS: ten concurrent owners, ready-worker dispatch, no duplicate projects, failure isolation, all sessions closed"
    )


def check_resume():
    from fl_curiosity.freelancehunt.legacy import runs_main as main

    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp) / "scripts/freelancehunt/state/group8-projects-run"
        folder.mkdir(parents=True)
        a = {"url": "https://freelancehunt.com/project/test/1.html", "category_ids": [192]}
        b = {"url": "https://freelancehunt.com/project/test/2.html", "category_ids": [192]}
        state = {
            "queue": [a, b],
            "saved": [{"url": a["url"]}],
            "errors": [{"url": b["url"]}],
            "complete": False,
        }
        (folder / "state.json").write_text(json.dumps(state), encoding="utf-8")

        def stream(jobs, **options):
            assert jobs == [b]
            yield {
                "url": b["url"],
                "profile_id": 0,
                "data": {"project_id": 2, "attachment": {"complete": True}},
            }

        owner = threading.get_ident()

        def save(*args):
            assert threading.get_ident() == owner
            return {"projects": 1}

        with (
            patch.object(main, "__file__", str(Path(temp) / "scripts/freelancehunt/runs/main.py")),
            patch.object(main, "available_profiles", return_value=([0], [])),
            patch.object(main, "parallel_shots", side_effect=stream),
            patch.object(main, "save_project", side_effect=save),
            patch.object(main, "main", side_effect=AssertionError("Listing repeated")),
        ):
            result = main.collect_group_projects(workers=1, resume=True)
        assert (
            result["complete"] and len(result["saved"]) == 2 and len(result["previous_errors"]) == 1
        )
    print("PASS: resume skips saved projects, retains previous errors, writes on consumer thread")


if __name__ == "__main__":
    check_parallel()
    check_resume()
