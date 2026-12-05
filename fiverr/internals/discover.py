"""One discovery call from a JSON request file to an atomically written JSON result; no crawl loop or database."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

from ..shot import FiverrDiscovery

METHODS = ("sitemap", "category", "seller", "search", "related", "external")


def run(request, *, sdk=None):
    if not isinstance(request, dict) or request.get("method") not in METHODS:
        raise ValueError("unknown_discovery_method")
    sdk = sdk if sdk is not None else FiverrDiscovery()
    method = request["method"]
    if method == "external":
        result = sdk.external(
            request.get("items"), source=request.get("source", "provided-results")
        )
    else:
        result = getattr(sdk, method)(request.get("url"))
    return result.to_dict()


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path, required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args(argv)
    with args.input.open(encoding="utf-8-sig") as source:
        result = run(json.load(source))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=args.output.parent, delete=False
        ) as output:
            temporary = Path(output.name)
            json.dump(result, output, ensure_ascii=False, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, args.output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print(str(args.output.resolve()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
