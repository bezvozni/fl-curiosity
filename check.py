"""Unified quality gate for fl-curiosity: guards, Black style and the Python suite."""

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
SKIP_DIRS = {".git", "data", "state", "__pycache__", "node_modules", ".venv"}
TEXT_SUFFIXES = {".py", ".mjs", ".js", ".json", ".toml", ".yml", ".yaml", ".ps1"}
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "routes", "example.com", "proxy", "hub"}

DIRECT_HUB_RE = re.compile(r"\b18889\b")
SESSION_PROVIDER_RE = re.compile(r"\bsession_provider\b")
# Three layers (ADR-0010): only gateway.py talks to the network, only a site adapter
# <site>/fetch.py asks it for pages; parsers, collectors and stores never do.
NETWORK_LIBRARY_RE = re.compile(
    r"^\s*(?:import|from)\s+(?:requests|curl_cffi|httpx|aiohttp|urllib3|yt_dlp|playwright"
    r"|socket|http\.client|urllib\.request)\b|^\s*from\s+urllib\s+import\s+.*\brequest\b"
)
GATEWAY_FETCH_RE = re.compile(
    r"^\s*from\s+\.+gateway\s+import\s+.*\b(?:fetch|fetch_with_headers|session_proxy)\b"
)
SECRET_PATTERNS = (
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("github_token", re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("api_secret_key", re.compile(r"\bsk-(?:proj-|live-|ant-)?[A-Za-z0-9_-]{24,}\b")),
)
PROXY_CREDS_RE = re.compile(r"https?://[^:@/\s\"'<>]+:[^@/\s\"'<>]+@([^:/\s\"'<>]+)")
ADR_FILE_RE = re.compile(r"^\d{4}-.+\.md$")
# Result databases hold the collected data and live in the earnings root (paths.RESULTS_DIR),
# never in a checkout's data folder. Service databases (queues, HTTP captures) stay there.
REPO_DATABASE_RE = re.compile(
    r"(?:_DATA\b.*?|\bdata[/\\][^\s'\"]*?)([A-Za-z0-9_.-]+\.(?:sqlite3?|db))\b"
)
SERVICE_DATABASES = {"queue.sqlite", "http.sqlite", "replay.sqlite"}
ADR_PATH_REF_RE = re.compile(r"`([A-Za-z0-9_./-]+\.(?:py|mjs|yml|yaml|toml|json|md))`")


@dataclass(frozen=True)
class Violation:
    rule: str
    path: str
    line: int
    detail: str

    def format(self) -> str:
        loc = f"{self.path}:{self.line}" if self.line else self.path
        return f"[{self.rule}] {loc}: {self.detail}"


def iter_repo_files(root: Path):
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for fname in sorted(files):
            yield Path(dirpath) / fname


def run_guards(root: Path = ROOT) -> list[Violation]:
    violations: list[Violation] = []
    for path in iter_repo_files(root):
        rel = path.relative_to(root)
        rel_posix = rel.as_posix()
        in_tests = rel.parts[:1] == ("tests",)
        in_fixtures = rel.parts[:2] == ("tests", "fixtures")

        if not in_tests and path.name.startswith("test_") and path.suffix in {".py", ".mjs"}:
            violations.append(
                Violation(
                    "stray_test_file",
                    rel_posix,
                    0,
                    "Test files must live under tests/",
                )
            )

        if path.suffix not in TEXT_SUFFIXES:
            continue

        text = path.read_text(encoding="utf-8", errors="replace")
        is_guard_self = rel_posix == "check.py"

        for lineno, line in enumerate(text.splitlines(), 1):
            if not in_tests and not is_guard_self:
                if DIRECT_HUB_RE.search(line):
                    violations.append(
                        Violation(
                            "direct_vpn_hub",
                            rel_posix,
                            lineno,
                            "Direct VPN Hub port 18889 is forbidden; use Request Gateway (18890)",
                        )
                    )
                if SESSION_PROVIDER_RE.search(line):
                    violations.append(
                        Violation(
                            "session_provider_forbidden",
                            rel_posix,
                            lineno,
                            "session_provider is retired; use fl_curiosity.gateway",
                        )
                    )

                if path.suffix == ".py" and rel_posix != "gateway.py":
                    adapter = path.name == "fetch.py" and len(rel.parts) == 2
                    # yt-dlp is allowed in an adapter: it runs through a gateway proxy.
                    library = NETWORK_LIBRARY_RE.search(line)
                    if (library and not (adapter and "yt_dlp" in line)) or (
                        not adapter and GATEWAY_FETCH_RE.search(line)
                    ):
                        violations.append(
                            Violation(
                                "network_outside_gateway",
                                rel_posix,
                                lineno,
                                "Network belongs to gateway.py; sites ask it in <site>/fetch.py",
                            )
                        )

                if path.suffix in {".py", ".ps1"}:
                    for name in REPO_DATABASE_RE.findall(line):
                        if name not in SERVICE_DATABASES:
                            violations.append(
                                Violation(
                                    "result_db_in_repo",
                                    rel_posix,
                                    lineno,
                                    f"Result database {name} must use paths.RESULTS_DIR",
                                )
                            )

            for secret_name, rx in SECRET_PATTERNS:
                if rx.search(line):
                    violations.append(
                        Violation(
                            f"secret_{secret_name}",
                            rel_posix,
                            lineno,
                            f"Potential {secret_name} detected",
                        )
                    )

            if not in_tests or in_fixtures:
                match = PROXY_CREDS_RE.search(line)
                if match and match.group(1).lower() not in LOOPBACK_HOSTS:
                    violations.append(
                        Violation(
                            "secret_proxy_credentials",
                            rel_posix,
                            lineno,
                            f"Embedded non-loopback proxy credentials ({match.group(1)})",
                        )
                    )
    violations.extend(check_adr_links(root))
    return violations


def check_adr_links(root: Path) -> list[Violation]:
    adr_dir = root / "docs" / "adr"
    if not adr_dir.is_dir():
        return []
    violations: list[Violation] = []
    index_path = adr_dir / "README.md"
    index_text = index_path.read_text(encoding="utf-8") if index_path.is_file() else ""
    for path in sorted(adr_dir.iterdir()):
        if (
            not path.is_file()
            or not ADR_FILE_RE.match(path.name)
            or path.name == "0000-template.md"
        ):
            continue
        rel_posix = path.relative_to(root).as_posix()
        if path.name not in index_text:
            violations.append(
                Violation(
                    "adr_unindexed",
                    rel_posix,
                    0,
                    "ADR must be listed in docs/adr/README.md",
                )
            )
        lines = path.read_text(encoding="utf-8").splitlines()
        section_lines: list[str] = []
        in_verification = False
        for line in lines:
            if line.startswith("## "):
                if in_verification:
                    break
                if line.strip() == "## Verification":
                    in_verification = True
                    continue
            elif in_verification:
                section_lines.append(line)
        if not in_verification:
            violations.append(
                Violation(
                    "adr_missing_verification",
                    rel_posix,
                    0,
                    "ADR must contain a '## Verification' section",
                )
            )
            continue
        refs = ADR_PATH_REF_RE.findall("\n".join(section_lines))
        if not refs:
            violations.append(
                Violation(
                    "adr_missing_verification",
                    rel_posix,
                    0,
                    "ADR '## Verification' section must reference at least one test/check file",
                )
            )
            continue
        for ref in refs:
            if not (root / ref).is_file():
                violations.append(
                    Violation(
                        "adr_broken_reference",
                        rel_posix,
                        0,
                        f"Verification target does not exist: {ref}",
                    )
                )
    return violations


def run_step(name: str, fn) -> tuple[str, bool, float]:
    started = time.perf_counter()
    print(f"=== {name} ===", flush=True)
    ok = fn()
    elapsed = time.perf_counter() - started
    status = "PASS" if ok else "FAIL"
    print(f"--- {name}: {status} ({elapsed:.2f}s) ---\n", flush=True)
    return name, ok, elapsed


def step_guards(root: Path) -> bool:
    violations = run_guards(root)
    if not violations:
        print(
            "Guards OK: 0 violations (layout, Gateway-only, network only in gateway.py and site "
            "adapters, no session_provider, no secrets, "
            "result databases outside the repo, ADR links)."
        )
        return True
    for violation in violations:
        print(violation.format(), file=sys.stderr)
    print(f"Guards FAILED: {len(violations)} violation(s).", file=sys.stderr)
    return False


def step_style(root: Path) -> bool:
    cmd = [
        sys.executable,
        "-X",
        "utf8",
        "-B",
        str(root / "run.py"),
        "--module",
        "fl_curiosity.check_style",
    ]
    return subprocess.run(cmd, cwd=root).returncode == 0


def step_python(root: Path, legacy_root: Path | None) -> bool:
    cmd = [
        sys.executable,
        "-X",
        "utf8",
        "-B",
        str(root / "run.py"),
        "--module",
        "fl_curiosity.verify_recovery",
    ]
    if legacy_root is not None:
        cmd.extend(["--legacy-root", str(legacy_root)])
    return subprocess.run(cmd, cwd=root).returncode == 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--quick",
        action="store_true",
        help="Run fast local checks only: guards + Black style",
    )
    parser.add_argument(
        "--only",
        choices=("guards", "style", "python"),
        help="Run a single check stage",
    )
    parser.add_argument("--legacy-root", type=Path)
    args = parser.parse_args(argv)

    if args.only:
        stages = [args.only]
    elif args.quick:
        stages = ["guards", "style"]
    else:
        stages = ["guards", "style", "python"]

    runners = {
        "guards": lambda: step_guards(ROOT),
        "style": lambda: step_style(ROOT),
        "python": lambda: step_python(ROOT, args.legacy_root),
    }

    results = [run_step(stage, runners[stage]) for stage in stages]
    total = sum(elapsed for _, _, elapsed in results)
    summary = ", ".join(f"{name}={'OK' if ok else 'FAIL'}" for name, ok, _ in results)
    print(f"SUMMARY ({total:.2f}s): {summary}")
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
