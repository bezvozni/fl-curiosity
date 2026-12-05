"""HTTP collect/resume and historical snapshot import/export."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import os
import shutil
import tempfile
from urllib.parse import urlencode
from contextlib import contextmanager
from ..paths import UPWORK_CATALOGUE_DB, UPWORK_DATA
from .dom_parser import Catalogue, load

ROOT = Path(__file__).resolve().parent


@contextmanager
def browser_route(provider="auto"):
    from ..gateway import GatewayClient
    from ..network import proxy_options

    directory = UPWORK_DATA / "routes"
    directory.mkdir(parents=True, exist_ok=True)
    client = GatewayClient()
    session = client.create_session(
        "upwork",
        ttl_seconds=3600,
        domains=("upworkcdn.com", "cloudflare.com"),
    )
    route = {
        "local_proxy_url": session["proxy_url"],
        "expires_at": session["expires_at"],
    }
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", suffix=".json", dir=directory, delete=False
        ) as stream:
            path = Path(stream.name)
            json.dump({"proxy": proxy_options(route), "expires_at": route["expires_at"]}, stream)
        try:
            yield path
        finally:
            path.unlink(missing_ok=True)
    finally:
        client.close_session(session["session_id"])


def run_browser(cmd, provider, runtime=None):
    executable = shutil.which("node.exe") or shutil.which("node")
    if not executable:
        raise ValueError("node_not_installed")
    runtime = runtime or os.environ.get("PARSER_NODE_RUNTIME")
    bundled = (
        Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/package.json"
    )
    if not runtime and (bundled.parent / "node_modules/playwright/package.json").is_file():
        runtime = str(bundled)
    with browser_route(provider) as route:
        args = [executable, *cmd[1:], "--route-file", str(route)]
        if runtime:
            args.extend(["--runtime", runtime])
        return subprocess.call(args, cwd=ROOT)


def known_ids(catalogue):
    ids = {j["job_id"] for j in catalogue.jobs() if j["latest_detail"]}
    # Exclude previously read legacy IDs without relabelling their provenance as DOM.
    fixtures = ROOT.parent / "tests" / "fixtures" / "upwork"
    for folder in (fixtures / "raw-web", fixtures):
        for f in folder.glob("*.web.json"):
            d = load(f)
            if d.get("status") == "error":
                continue
            m = re.search(r"~(0\d+)", d.get("url", ""))
            if m:
                ids.add("~" + m[1])
    evidence = fixtures / "access-probe/search-interface-evidence-20260925.json"
    if evidence.exists():
        m = re.search(r"~(0\d+)", load(evidence)["detail_comparison"]["card"]["url"])
        if m:
            ids.add("~" + m[1])
    return sorted(ids)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["import", "collect", "crawl", "export"])
    p.add_argument("--run", type=Path)
    p.add_argument("--db", type=Path, default=UPWORK_CATALOGUE_DB)
    p.add_argument("--output", type=Path, default=UPWORK_DATA / "view")
    p.add_argument("--limit", type=int)
    p.add_argument("--provider", default="auto")
    p.add_argument("--runtime")
    p.add_argument("--interval", type=int, default=15000)
    p.add_argument("--query", default="video editing")
    p.add_argument("--stop-after", type=int)
    p.add_argument("--resume-blocked", action="store_true")
    p.add_argument("--scope", type=Path, default=ROOT / "collection-scope.json")
    p.add_argument("--action-budget", type=int)
    p.add_argument("--phase", choices=["all", "discovery", "details", "interleaved"], default="all")
    p.add_argument("--max-requests", type=int)
    p.add_argument("--workers", type=int, default=1)
    p.add_argument("--solve-challenges", action="store_true")
    p.add_argument("--stop-file", type=Path)
    a = p.parse_args(argv)
    if a.command != "export" and not a.run:
        p.error("--run is required")
    c = Catalogue(a.db)
    code = 0
    try:
        if a.command in ("collect", "crawl"):
            from .http import collect_run
            from .parser import BASE, start_url

            if a.runtime:
                p.error(
                    "--runtime applies only to historical browser tools; HTTP collection does not use it"
                )
            sources = [start_url(a.query)]
            interval = a.interval
            if a.command == "crawl":
                scope = load(a.scope)
                routes = scope.get("routes")
                if (
                    not isinstance(routes, list)
                    or not routes
                    or any(
                        not isinstance(r, dict) or not isinstance(r.get("params"), dict)
                        for r in routes
                    )
                ):
                    p.error("Scope requires explicit route params")
                sources = [
                    BASE + "/nx/search/jobs/?" + urlencode({**route["params"], "page": 1})
                    for route in routes
                ]
                interval = max(interval, scope.get("min_action_interval_ms", 0))
            limits = [v for v in (a.max_requests, a.action_budget) if v is not None]
            budget = min(limits) if limits else 20
            prior = load(a.run / "http-run.json") if (a.run / "http-run.json").exists() else {}
            item_limit = a.limit if a.limit is not None else prior.get("item_limit", 5)
            excluded = prior["excluded_ids"] if "excluded_ids" in prior else known_ids(c)
            result = collect_run(
                a.run,
                sources,
                provider=a.provider,
                max_requests=budget,
                pause=interval / 1000,
                phase=a.phase,
                retry_failed=a.resume_blocked,
                catalogue=c,
                stop_after=a.stop_after,
                item_limit=item_limit if a.command == "collect" else None,
                excluded_ids=excluded if a.command == "collect" else (),
                workers=a.workers,
                solve_challenges=a.solve_challenges,
                stop_file=a.stop_file,
            )
            print(json.dumps(result, ensure_ascii=False))
            code = 0 if result["phase_complete"] else 2
        elif a.command == "import":
            if (a.run / "http-run.json").exists():
                from ..artifacts import read_json
                from ..store import Store
                from .http import project_catalogue

                store = Store(a.run / "http.sqlite")
                try:
                    project_catalogue(
                        store, c, read_json(a.run / "http-run.json")["run_ids"].values()
                    )
                finally:
                    store.close()
            elif load(a.run / "queue.json").get("schema_version") == 3:
                if c.import_crawl(a.run):
                    code = 2
            else:
                c.import_run(a.run)
        print(json.dumps(c.export(a.output)))
    finally:
        c.db.close()
    raise SystemExit(code)


if __name__ == "__main__":
    main()
