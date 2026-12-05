"""Freelancehunt HTML shots, saved-response parsing, savers and API resources."""

import argparse
import hashlib
import json
from pathlib import Path

from .. import telemetry
from ..artifacts import read_json, write_json
from ..paths import FREELANCEHUNT_API_DB
from . import api_resources
from .legacy.save_files import DATABASE, prepare_database, save_showcase


def initialize(database):
    database = Path(database)
    database.parent.mkdir(parents=True, exist_ok=True)
    if not database.exists():
        database.touch()
    prepare_database(database)


@telemetry.committed
def save(kind, value, database):
    initialize(database)
    if kind == "project":
        from .legacy.save_project import save_project

        return save_project([value], database)
    if kind == "employer":
        from .legacy.save_employer import save_employer

        return save_employer(value, database)
    if kind == "freelancer":
        from .legacy.save_freelancer import save_freelancer

        return save_freelancer(value, database)
    return save_showcase(value, database=database)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--db", type=Path, default=DATABASE)
    for command in ("shot", "parse"):
        p = sub.add_parser(command)
        p.add_argument("kind", choices=("project", "employer", "freelancer", "showcase"))
        p.add_argument("source")
        p.add_argument("--output", type=Path, required=True)
        p.add_argument("--db", type=Path)
        if command == "shot":
            p.add_argument("--provider", default="auto")
    api = sub.add_parser("api")
    api.add_argument("--url", required=True)
    api.add_argument("--max-requests", type=int, default=10)
    api.add_argument("--provider", default="auto")
    api.add_argument("--db", type=Path, default=FREELANCEHUNT_API_DB)
    args = parser.parse_args(argv)
    if args.command == "init":
        initialize(args.db)
        print(str(args.db.resolve()))
        return 0
    if args.command == "api":
        from ..runner import collect
        from ..store import Store
        from ..transport import HubTransport

        if args.max_requests < 1:
            parser.error("max-requests must be positive")
        store = Store(args.db)
        try:
            with HubTransport(api_resources.DOMAINS, provider=args.provider) as transport:
                result = collect(
                    store,
                    api_resources,
                    transport,
                    source_url=args.url,
                    max_requests=args.max_requests,
                    details=False,
                )
            print(json.dumps(result, ensure_ascii=False))
            return 0 if result["status"] == "complete" else 2
        finally:
            store.close()
    if args.command == "parse":
        from importlib import import_module

        module = import_module(".shot_" + args.kind, __package__)
        value = getattr(module, "parse_" + args.kind)(
            json.loads(Path(args.source).read_text(encoding="utf-8-sig"))
        )
    else:
        from .internals.pool import shot_session

        def archive_raw(raw):
            encoded = json.dumps(raw, ensure_ascii=False, sort_keys=True).encode("utf-8")
            path = (
                args.output.parent
                / "raw"
                / ("freelancehunt-" + hashlib.sha256(encoded).hexdigest() + ".json")
            )
            if path.exists():
                if read_json(path) != raw:
                    raise ValueError("raw_capture_collision")
            else:
                write_json(path, raw)

        with shot_session(provider=args.provider) as collect:
            value = (
                collect([args.source], on_raw=archive_raw)[0]
                if args.kind == "project"
                else collect(args.source, kind=args.kind, on_raw=archive_raw)
            )
    write_json(args.output, value)
    if args.db:
        save(args.kind, value, args.db)
    print(str(args.output.resolve()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
