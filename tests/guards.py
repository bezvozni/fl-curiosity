"""Repository guards: rules a grep can check, run by tests/core/test_check_guards.py.

Layout, network only in the gateway client and site adapters, no secrets, result databases
outside the checkout, every ADR indexed and verified.
"""

from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import re

ROOT = Path(__file__).resolve().parents[1]
SOURCE_PREFIX = "src/"
SKIP_DIRS = {".git", "data", "state", "__pycache__", "node_modules", ".venv"}
TEXT_SUFFIXES = {".py", ".mjs", ".js", ".json", ".toml", ".yml", ".yaml", ".ps1"}
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "routes", "example.com", "proxy", "hub"}

DIRECT_HUB_RE = re.compile(r"\b18889\b")
SESSION_PROVIDER_RE = re.compile(r"\bsession_provider\b")
# Three layers (ADR-0010): only collector/gateway.py talks to the network, only a site adapter
# <site>/fetch.py asks it for pages; parsers, collectors and stores never do.
NETWORK_LIBRARY_RE = re.compile(
    r"^\s*(?:import|from)\s+(?:requests|curl_cffi|httpx|aiohttp|urllib3|yt_dlp|playwright"
    r"|socket|http\.client|urllib\.request)\b|^\s*from\s+urllib\s+import\s+.*\brequest\b"
)
GATEWAY_FETCH_RE = re.compile(r"^\s*from\s+(?:\.+|collector\.)gateway\s+import\s+.*\bfetch\b")
SECRET_PATTERNS = (
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("github_token", re.compile(r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("api_secret_key", re.compile(r"\bsk-(?:proj-|live-|ant-)?[A-Za-z0-9_-]{24,}\b")),
)
PROXY_CREDS_RE = re.compile(r"https?://[^:@/\s\"'<>]+:[^@/\s\"'<>]+@([^:/\s\"'<>]+)")
ADR_FILE_RE = re.compile(r"^\d{4}-.+\.md$")
# Result databases hold the collected data and live in the workspace root (paths.RESULTS_DIR),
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
        # Code rules name files by their module path: src/upwork/fetch.py is upwork/fetch.py
        # to them, src/collector/gateway.py is collector/gateway.py.
        code = PurePosixPath(rel_posix.removeprefix(SOURCE_PREFIX))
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
        is_guard_self = rel_posix == "tests/guards.py"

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
                            "session_provider is retired; use collector.gateway",
                        )
                    )

                if path.suffix == ".py" and code.as_posix() != "collector/gateway.py":
                    adapter = (
                        path.name == "fetch.py"
                        and len(code.parts) == 2
                        and code.parts[0] != "collector"
                    )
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
            if not (root / ref).is_file() and not (root / SOURCE_PREFIX / ref).is_file():
                violations.append(
                    Violation(
                        "adr_broken_reference",
                        rel_posix,
                        0,
                        f"Verification target does not exist: {ref}",
                    )
                )
    return violations
