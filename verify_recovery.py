"""Run restored contracts; optional local Chrome fixtures and historical migration."""

import argparse
import importlib
import os
from pathlib import Path
import tempfile
import unittest

CHECKS = {
    "check_categories": ("check_categories",),
    "check_project_category": ("check_project_category",),
    "check_project_attachments": ("check_project_attachments",),
    "check_files": ("check_files",),
    "check_attachments": ("check_attachments",),
    "check_freelancer_collection": ("check_collection",),
    "check_portfolio": ("check_portfolio", "check_downloader"),
    "check_shot_interface": ("check_interface", "check_categories"),
    "check_parallel_shots": ("check_parallel", "check_resume"),
    "check_monitor": ("check_pool", "check_storage", "check_cycles"),
    "check_backfill": ("check",),
    "check_media_ranges": ("check_ranges", "check_stream"),
}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser-fixtures", action="store_true")
    parser.add_argument(
        "--legacy-root",
        type=Path,
        help="Optional preserved data for the full v5 migration regression",
    )
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parent
    temporary = root / "state/tests"
    temporary.mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = str(temporary)
    os.environ["TMPDIR"] = str(temporary)
    if args.legacy_root:
        os.environ["PARSER_LEGACY_ROOT"] = str(args.legacy_root.resolve())
    modules = [
        "fl_parsing.test_captcha_policy",
        "fl_parsing.test_core",
        "fl_parsing.test_maintenance",
        "fl_parsing.test_managed_transport",
        "fl_parsing.test_layout",
        "fl_parsing.test_parallel",
        "fl_parsing.test_platforms",
        "fl_parsing.test_legacy_fields",
        "fl_parsing.test_modular",
    ]
    for platform in ("fiverr", "freelancehunt", "upwork"):
        modules.extend(
            "fl_parsing." + platform + "." + p.stem
            for p in sorted((root / platform).glob("test*.py"))
        )
    suite = unittest.defaultTestLoader.loadTestsFromNames(modules)
    checks = dict(CHECKS)
    if args.browser_fixtures:
        checks["check_scroll"] = ("check_scroll",)
        checks["check_shot_spec"] = ("check_spec",)
        checks["check_portfolio"] += ("check_page_spec",)
    for module, names in checks.items():
        loaded = importlib.import_module("fl_parsing.freelancehunt.tests." + module)
        for name in names:
            suite.addTest(unittest.FunctionTestCase(getattr(loaded, name)))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
