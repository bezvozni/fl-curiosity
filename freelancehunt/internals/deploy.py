"""Run Freelancehunt from a tagged production checkout, never from a working folder.

test [--ref main]  check a commit in a clean checkout on new empty databases
cut [--ref main]   run the same test and tag the commit fh-YYYY.MM.DD-N
deploy <tag>       drain the collector, switch the checkout, start, verify or roll back
rollback           deploy the previous tag
status             show the release and the collector state

A deploy pauses the collector with its own DRAIN file. STOP belongs to the user: it is
never created or removed here, and a present STOP refuses the deploy.

Each release runs with its own layout: a service folder (queue, captures, logs) and a
result database. The layout is recorded per tag, so a rollback reopens the folder and
database its release used and an old version never opens a newer database.
"""

import argparse
import datetime
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from ...artifacts import read_json, run_lock, write_json
from ...paths import DATA_DIR, DEV_TOOLS, FREELANCEHUNT_DB, REPO_ROOT

EARNINGS = Path("D:/coding-agents/earnings")
PROD = EARNINGS / ".prod-fh"
CUT = EARNINGS / ".worktrees" / "fh-release-check"
PYTHON = Path("D:/coding-agents/tools/python311/python.exe")
TAG_PREFIX = "fh-"


def package(checkout):
    """Releases before the rename to fl-curiosity run under the fl_parsing package."""
    try:
        launcher = (Path(checkout) / "run.py").read_text(encoding="utf-8")
    except OSError:
        return "fl_curiosity"
    return "fl_curiosity" if '"fl_curiosity"' in launcher else "fl_parsing"


# Where each command lives, newest layout first; tags cut before a layout change keep theirs.
LAYOUTS = {
    "supervise": ("runs/fh_collect.py", "freelancehunt/supervise.py"),
    "fresh_databases": (
        "freelancehunt/internals/fresh_databases.py",
        "freelancehunt/fresh_databases.py",
    ),
}


def module(checkout, name):
    """The module that runs a command in this checkout, as its own layout places it."""
    candidates = LAYOUTS[name]
    found = next((p for p in candidates if (Path(checkout) / p).is_file()), candidates[-1])
    return ".".join([package(checkout), *Path(found).with_suffix("").parts])


def environment(data, results, test=None):
    """Both variable spellings, so releases from before the rename read them too.

    ``test`` names a test version (see instance.py); without it the launch is main.
    Releases from before instance.py ignore the role and use the folders only.
    """
    values = {}
    for prefix in ("FL_CURIOSITY", "FL_PARSING"):
        values[f"{prefix}_DATA_DIR"] = str(data)
        values[f"{prefix}_RESULTS_DIR"] = str(results)
    values["FL_CURIOSITY_ROLE"] = "test" if test else "main"
    values["FL_CURIOSITY_INSTANCE"] = test or "main"
    return values


class DeployError(RuntimeError):
    pass


class System:
    def git(self, *args, cwd=REPO_ROOT):
        result = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8"
        )
        if result.returncode:
            raise DeployError(f"git {args[0]}: {result.stderr.strip()}")
        return result.stdout.strip()

    def check(self, checkout, data):
        """Test a clean checkout on databases created only for this run."""
        # The checkout has no ignored data folder, so it borrows the installed style tools.
        test = environment(data, data, f"deploy-{Path(data).name}")
        env = {**os.environ, **test, "PYTHONPATH": str(DEV_TOOLS)}
        env.pop("FL_CURIOSITY_INSTANCE_ID", None)
        create = ["run.py", "--module", module(checkout, "fresh_databases")]
        for arguments in (create, ["check.py"]):
            command = [str(PYTHON), "-X", "utf8", "-B", *arguments]
            if subprocess.run(command, cwd=checkout, env=env).returncode:
                return False
        return True

    def launch(self, prod, data, layout, workers, solve_challenges):
        """Create through WMI, so the collector outlives the session that deployed it."""
        stamp = time.strftime("%Y%m%d-%H%M%S")
        folder, database = Path(layout["folder"]), Path(layout["database"])
        logs = folder / f"supervisor-{stamp}.log"
        variables = environment(data, database.parent).items()
        inner = (
            "".join(f'set "{name}={value}"&& ' for name, value in variables)
            + f'"{PYTHON}" -X utf8 -B "{prod / "run.py"}" '
            f'--module {module(prod, "supervise")} --folder "{folder}" --db "{database}" '
            f"--workers {workers}"
            + (" --solve-challenges" if solve_challenges else "")
            + f' >> "{logs}" 2>&1'
        )
        script = (
            "$s=New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly "
            "-Property @{ShowWindow=[uint16]0};"
            "$r=Invoke-CimMethod Win32_Process Create -Arguments @{"
            "CommandLine=$env:FH_COMMAND;CurrentDirectory=$env:FH_CWD;"
            "ProcessStartupInformation=$s};exit $r.ReturnValue"
        )
        env = {**os.environ, "FH_COMMAND": f'cmd.exe /d /s /c "{inner}"', "FH_CWD": str(prod)}
        command = ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]
        if subprocess.run(command, env=env).returncode:
            raise DeployError("the collector process was not created")

    def sleep(self, seconds):
        time.sleep(seconds)

    def now(self):
        return time.time()


def wait(system, condition, seconds, what):
    end = system.now() + seconds
    while not condition():
        if system.now() >= end:
            raise DeployError(f"{what}: not reached in {seconds} s")
        system.sleep(2)


def free(folder):
    try:
        with run_lock(folder):
            return True
    except OSError:
        return False


def idle(watch):
    return free(watch) and free(watch / "supervisor")


def load(path):
    try:
        return read_json(path)
    except (OSError, ValueError):
        return {}


class Deployer:
    def __init__(self, system, prod=PROD, data=DATA_DIR, database=FREELANCEHUNT_DB):
        self.system, self.prod, self.data = system, Path(prod), Path(data)
        self.watch = self.data / "freelancehunt" / "watch"
        self.database = Path(database)
        self.record_path = self.data / "freelancehunt" / "release.json"

    def default_layout(self):
        return {"folder": str(self.watch), "database": str(self.database)}

    def layout(self, tag, record=None):
        """The layout a release was deployed with; releases before layouts used the default."""
        record = load(self.record_path) if record is None else record
        return record.get("layouts", {}).get(tag) or self.default_layout()

    def require_no_stop(self, *layouts):
        for layout in layouts or (self.default_layout(),):
            if (Path(layout["folder"]) / "STOP").exists():
                raise DeployError("the user's STOP file is present; nothing was changed")

    def test(self, ref):
        """Check a commit on new databases; keep them only when the check fails."""
        commit = self.system.git("rev-parse", "--verify", ref + "^{commit}")
        root = self.data / "test-runs" / uuid.uuid4().hex[:8]
        root.mkdir(parents=True)
        checkout = CUT.with_name(f"{CUT.name}-{root.name}")
        self.system.git("worktree", "add", "--detach", str(checkout), commit)
        try:
            passed = self.system.check(checkout, root)
        finally:
            self.system.git("worktree", "remove", "--force", str(checkout))
        if not passed:
            raise DeployError(f"tests failed on {commit[:8]}; nothing tagged; data kept in {root}")
        shutil.rmtree(root)
        return commit

    def cut(self, ref, today=None):
        commit = self.system.git("rev-parse", "--verify", ref + "^{commit}")
        self.test(commit)
        stem = TAG_PREFIX + (today or datetime.date.today()).strftime("%Y.%m.%d") + "-"
        numbers = [
            int(tag[len(stem) :])
            for tag in self.system.git("tag", "--list", stem + "*").split()
            if tag[len(stem) :].isdigit()
        ]
        tag = stem + str(max(numbers, default=0) + 1)
        self.system.git("tag", "-a", tag, commit, "-m", f"Release {tag}: check.py passed")
        return tag

    def checkout(self, commit):
        if not self.prod.exists():
            self.system.git("worktree", "add", "--detach", str(self.prod), commit)
            return
        if self.system.git("status", "--porcelain", "--untracked-files=no", cwd=self.prod):
            raise DeployError("production files were edited; refusing to overwrite them")
        self.system.git("checkout", "--detach", "--quiet", commit, cwd=self.prod)

    def start(self, commit, layout, workers, solve, settle):
        # The first status of a fresh checkout is slow; the launch reads its commit the same way.
        self.system.git("status", "--porcelain", cwd=self.prod)
        self.require_no_stop(layout)
        watch = Path(layout["folder"])
        watch.mkdir(parents=True, exist_ok=True)
        began = self.system.now()
        self.system.launch(self.prod, self.data, layout, workers, solve)

        def ready():
            state = load(watch / "process.json")
            return (
                state.get("running") is True
                and not state.get("fatal")
                and state.get("started_at", 0) >= began
                and state.get("source_commit") == commit
            )

        wait(self.system, ready, 180, "collector start")
        self.system.sleep(settle)
        state = load(watch / "process.json")
        supervisor = load(watch / "supervisor.json")
        stale = self.system.now() - state.get("updated_at", 0) > 30
        if not ready() or stale or supervisor.get("restarts") != 0:
            raise DeployError("the collector did not stay healthy")

    def switch(self, commit, running, layout, workers, solve, settle):
        """Drain the running layout's collector, then start the commit on its own layout."""
        folders = {Path(running["folder"]), Path(layout["folder"])}
        drain = Path(running["folder"]) / "DRAIN"
        drain.parent.mkdir(parents=True, exist_ok=True)
        write_json(drain, {"reason": "deploy", "commit": commit})
        try:
            # Accepted requests and saves finish first, so this can take minutes.
            wait(
                self.system,
                lambda: all(idle(folder) for folder in folders),
                1800,
                "collector drain",
            )
            self.checkout(commit)
        finally:
            drain.unlink(missing_ok=True)
        self.start(commit, layout, workers, solve, settle)

    def deploy(self, tag, workers=8, solve=False, settle=60, layout=None):
        if not tag.startswith(TAG_PREFIX):
            raise DeployError(f"not a Freelancehunt release: {tag}")
        record = load(self.record_path)
        current = record.get("current")
        running = self.layout(current, record)
        layout = layout or self.layout(tag, record)
        self.require_no_stop(running, layout)
        commit = self.system.git("rev-parse", "--verify", tag + "^{commit}")
        try:
            self.switch(commit, running, layout, workers, solve, settle)
        except DeployError as error:
            if not current or current == tag:
                raise
            old = self.system.git("rev-parse", "--verify", current + "^{commit}")
            # A refused switch may not have stopped anything; the same path restores both cases.
            self.switch(old, layout, running, workers, solve, settle)
            raise DeployError(f"{tag} failed ({error}); {current} is running again") from None
        if current != tag:
            record["previous"] = current
        record["current"] = tag
        layouts = record.setdefault("layouts", {})
        if current and current not in layouts:
            layouts[current] = running
        layouts[tag] = layout
        write_json(self.record_path, record)
        return tag

    def rollback(self, **options):
        previous = load(self.record_path).get("previous")
        if not previous:
            raise DeployError("no previous release recorded")
        return self.deploy(previous, **options)

    def status(self):
        record = load(self.record_path)
        watch = Path(self.layout(record.get("current"), record)["folder"])
        state = load(watch / "process.json")
        return {
            "release": record,
            "stop": (watch / "STOP").exists(),
            "idle": idle(watch),
            **{
                k: state.get(k)
                for k in ("source_commit", "updated_at", "last_save", "queue", "captcha")
            },
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("test", "cut"):
        commands.add_parser(name).add_argument("--ref", default="main")
    for name in ("deploy", "rollback"):
        command = commands.add_parser(name)
        if name == "deploy":
            command.add_argument("tag")
        command.add_argument("--workers", type=int, default=8)
        command.add_argument("--solve-challenges", action="store_true")
        if name == "deploy":
            # A new layout for this tag; omitted, the tag keeps its recorded one.
            command.add_argument("--folder", type=Path)
            command.add_argument("--db", type=Path)
    commands.add_parser("status")
    for command in commands.choices.values():
        command.add_argument("--data", type=Path, default=DATA_DIR)
    args = parser.parse_args(argv)
    deployer = Deployer(System(), data=args.data.resolve())
    try:
        if args.command == "cut":
            result = deployer.cut(args.ref)
        elif args.command == "test":
            result = deployer.test(args.ref)
        elif args.command == "status":
            result = deployer.status()
        else:
            options = {"workers": args.workers, "solve": args.solve_challenges}
            if args.command == "deploy":
                layout = None
                if args.folder or args.db:
                    known = deployer.layout(args.tag)
                    layout = {
                        "folder": str((args.folder or Path(known["folder"])).resolve()),
                        "database": str((args.db or Path(known["database"])).resolve()),
                    }
                result = deployer.deploy(args.tag, layout=layout, **options)
            else:
                result = deployer.rollback(**options)
    except DeployError as error:
        raise SystemExit(f"deploy: {error}") from None
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
