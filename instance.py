"""Who is running: the main version or a test version, and where its data lives.

Every launch through run.py binds one instance before any parser code runs:

* ``FL_CURIOSITY_ROLE``      ``main`` (default) or ``test``.
* ``FL_CURIOSITY_INSTANCE``  short name of a test version, e.g. ``fh-order``;
                             the main version is always called ``main``.
* ``FL_CURIOSITY_TEST_HOME`` parent folder of test data, default ``~/fl-curiosity-test``.

The data folder carries an ``instance.json`` marker with its role. A test
version refuses a folder marked ``main`` and an unmarked folder that already
holds data, both for its data folder and for its result databases; the main
version refuses a folder marked ``test``. Databases check the nearest marker
above them, so an explicit ``--db`` cannot cross over either. Each launch
appends one line to ``instances.jsonl`` in its data folder: role, name, branch,
commit, uncommitted changes, launch ID and process ID. Child processes inherit
the same launch through the environment.

Both versions solve CAPTCHA the same way: a test version is not cut off from
paid solving (decision of Ars, 2026-12-05: it costs next to nothing).

Command:
    run.py --module fl_curiosity.instance show
"""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import uuid

ROLE_ENV = "FL_CURIOSITY_ROLE"
NAME_ENV = "FL_CURIOSITY_INSTANCE"
ID_ENV = "FL_CURIOSITY_INSTANCE_ID"
TEST_HOME_ENV = "FL_CURIOSITY_TEST_HOME"
ROLES = ("main", "test")
NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
MARKER = "instance.json"
LAUNCHES = "instances.jsonl"
# Folders that show an unmarked folder already holds collector data.
DATA_FOLDERS = ("fiverr", "freelancehunt", "upwork")
# How far above a database to look for the marker of its folder.
MARKER_DEPTH = 6


class InstanceError(RuntimeError):
    pass


def role():
    value = (os.environ.get(ROLE_ENV) or "main").strip().lower()
    if value not in ROLES:
        raise InstanceError(f"{ROLE_ENV} must be main or test")
    return value


def name():
    if role() == "main":
        return "main"
    value = (os.environ.get(NAME_ENV) or "").strip().lower()
    if not NAME_PATTERN.fullmatch(value):
        raise InstanceError(f"A test version needs {NAME_ENV}: lowercase letters, digits, dashes")
    return value


def is_test():
    return role() == "test"


def default_data_dir(repo_root):
    """Data folder when FL_CURIOSITY_DATA_DIR is not set."""
    if role() == "main":
        return Path(repo_root) / "data"
    home = os.environ.get(TEST_HOME_ENV)
    base = Path(home) if home else Path.home() / "fl-curiosity-test"
    return base / name()


def tag():
    """Short label for logs, telemetry and the gateway: ``test/fh-order/1a2b3c4d5e6f``."""
    return f"{role()}/{name()}/{os.environ.get(ID_ENV) or '-'}"


def _git(repo_root, *args):
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def code_identity(repo_root):
    status = _git(repo_root, "status", "--porcelain", "--untracked-files=no")
    return {
        "branch": _git(repo_root, "rev-parse", "--abbrev-ref", "HEAD"),
        "commit": _git(repo_root, "rev-parse", "HEAD"),
        "uncommitted_changes": None if status is None else bool(status),
        "code_dir": str(Path(repo_root).resolve()),
    }


def read_marker(folder):
    path = Path(folder) / MARKER
    if not path.is_file():
        return None
    try:
        marker = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise InstanceError(f"Unreadable {path}") from None
    if not isinstance(marker, dict) or marker.get("role") not in ROLES:
        raise InstanceError(f"Invalid {path}")
    return marker


def holds_data(folder):
    folder = Path(folder)
    if not folder.is_dir():
        return False
    if any((folder / item).exists() for item in DATA_FOLDERS):
        return True
    return any(folder.glob("*.sqlite"))


def check_folder(folder, current_role, current_name):
    """Refuse a folder that belongs to the other version; return its marker."""
    folder = Path(folder)
    marker = read_marker(folder)
    if marker is None:
        if current_role == "test" and holds_data(folder):
            raise InstanceError(
                f"{folder} already holds unmarked data; a test version never writes there"
            )
        return None
    if marker["role"] != current_role:
        raise InstanceError(f"{folder} belongs to the {marker['role']} version")
    if current_role == "test" and marker.get("name") != current_name:
        raise InstanceError(f"{folder} belongs to test version {marker.get('name')!r}")
    return marker


def check_database(path):
    """Refuse a database inside a folder marked for the other version."""
    for folder in list(Path(path).resolve().parents)[:MARKER_DEPTH]:
        if (folder / MARKER).is_file():
            check_folder(folder, role(), name())
            return


def mark(folder, current_role, current_name, now):
    folder.mkdir(parents=True, exist_ok=True)
    if read_marker(folder) is not None:
        return
    marker = {"role": current_role, "name": current_name, "created_at": now}
    try:
        with (folder / MARKER).open("x", encoding="utf-8") as handle:
            json.dump(marker, handle, ensure_ascii=False, indent=1)
    except FileExistsError:
        # Another process created it in the meantime: check it once more.
        check_folder(folder, current_role, current_name)


def bind(repo_root, data_dir, results_dir=None, argv=()):
    """Check the folders, mark them and record this launch. Idempotent per process.

    The main version marks only its data folder: its results share the earnings
    root with other files. A test version marks both, since both are its own.
    """
    current_role = role()
    current_name = name()
    data_dir = Path(data_dir)
    folders = [data_dir]
    if results_dir is not None and Path(results_dir) != data_dir:
        folders.append(Path(results_dir))
    for folder in folders:
        check_folder(folder, current_role, current_name)
    inherited = os.environ.get(ID_ENV)
    launch_id = inherited or uuid.uuid4().hex[:12]
    os.environ[ROLE_ENV] = current_role
    os.environ[NAME_ENV] = current_name
    os.environ[ID_ENV] = launch_id
    now = datetime.now(timezone.utc).isoformat()
    for folder in folders if current_role == "test" else [data_dir]:
        mark(folder, current_role, current_name, now)
    record = {
        "at": now,
        "launch_id": launch_id,
        "child_of_launch": bool(inherited),
        "role": current_role,
        "name": current_name,
        **code_identity(repo_root),
        "pid": os.getpid(),
        "argv": list(argv),
    }
    with (data_dir / LAUNCHES).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def main(argv=None):
    from . import paths

    parser = argparse.ArgumentParser(description="Main/test version identity and data folders")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("show", help="Print this launch's role, code and data folders")
    parser.parse_args(argv)
    result = {
        "tag": tag(),
        "data_dir": str(paths.DATA_DIR),
        "results_dir": str(paths.RESULTS_DIR),
        "marker": read_marker(paths.DATA_DIR),
        **code_identity(paths.REPO_ROOT),
    }
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
