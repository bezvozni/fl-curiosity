"""Unit tests for the repository guards in tests/guards.py."""

from pathlib import Path
import tempfile
import unittest

from tests import guards as check
from tests.paths import REPO_ROOT, STATE_TESTS


class CheckGuardTests(unittest.TestCase):
    def setUp(self):
        STATE_TESTS.mkdir(parents=True, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=STATE_TESTS)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def write(self, rel: str, content: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def test_clean_repo_passes_guards(self):
        self.assertEqual([], check.run_guards(REPO_ROOT))

    def test_stray_test_outside_tests_is_rejected(self):
        self.write("fiverr/test_stray.py", "import unittest\n")
        rules = {v.rule for v in check.run_guards(self.root)}
        self.assertIn("stray_test_file", rules)

    def test_direct_vpn_hub_18889_is_rejected_in_runtime_code(self):
        self.write("upwork/client.py", 'URL = "http://127.0.0.1:18889/v1/lease"\n')
        rules = {v.rule for v in check.run_guards(self.root)}
        self.assertIn("direct_vpn_hub", rules)

    def test_session_provider_import_is_rejected_in_runtime_code(self):
        self.write("gateway_bad.py", "import session_provider\n")
        rules = {v.rule for v in check.run_guards(self.root)}
        self.assertIn("session_provider_forbidden", rules)

    def test_network_outside_gateway_and_site_adapters_is_rejected(self):
        self.write("src/upwork/parser.py", "import requests\n")
        self.write("src/fiverr/collect.py", "from collector.gateway import HTTPFailure, fetch\n")
        self.write("src/freelancehunt/internals/http.py", "from urllib import request\n")
        self.write("src/collector/workers.py", "from .gateway import fetch\n")
        self.write("src/fiverr/fetch.py", "from collector.gateway import HTTPFailure, fetch\n")
        self.write("src/collector/gateway.py", "from curl_cffi import requests\n")
        self.write(
            "src/upwork/watch.py", "from collector.gateway import GatewayBusy, HTTPFailure\n"
        )
        found = {v.path for v in check.run_guards(self.root) if v.rule == "network_outside_gateway"}
        self.assertEqual(
            found,
            {
                "src/upwork/parser.py",
                "src/fiverr/collect.py",
                "src/freelancehunt/internals/http.py",
                "src/collector/workers.py",
            },
        )

    def test_secrets_and_remote_proxy_creds_are_rejected(self):
        self.write("config.json", '{"proxy": "http://realuser:realpass@proxy.example.org:8000"}\n')
        self.write("tests/fixtures/core/leak.json", '{"token": "' + "ghp_" + "1" * 30 + '"}\n')
        rules = {v.rule for v in check.run_guards(self.root)}
        self.assertIn("secret_proxy_credentials", rules)
        self.assertIn("secret_github_token", rules)

    def test_result_database_inside_the_repo_is_rejected(self):
        self.write(
            "freelancehunt/save.py", 'DATABASE = FREELANCEHUNT_DATA / "freelancehunt.sqlite"\n'
        )
        self.write("upwork/run.ps1", "$Database = 'data/upwork/new-orders/orders.sqlite'\n")
        self.write("freelancehunt/queue.py", 'QUEUE = FREELANCEHUNT_DATA / "watch/queue.sqlite"\n')
        self.write("freelancehunt/ok.py", "DATABASE = FREELANCEHUNT_DB\n")
        found = {v.path for v in check.run_guards(self.root) if v.rule == "result_db_in_repo"}
        self.assertEqual(found, {"freelancehunt/save.py", "upwork/run.ps1"})

    def test_data_and_state_directories_are_ignored(self):
        self.write(
            "data/runtime.json",
            '{"hub": "http://127.0.0.1:18889", "k": "' + "ghp_" + "1" * 24 + '"}\n',
        )
        self.write(
            "state/runtime.json",
            '{"hub": "http://127.0.0.1:18889", "k": "' + "ghp_" + "1" * 24 + '"}\n',
        )
        self.assertEqual([], check.run_guards(self.root))

    def test_adr_without_index_or_verification_is_rejected(self):
        self.write("docs/adr/README.md", "# ADR\n")
        self.write("docs/adr/0001-sample.md", "# ADR-0001\n\n## Decision\nUse X.\n")
        rules = {v.rule for v in check.run_guards(self.root)}
        self.assertIn("adr_unindexed", rules)
        self.assertIn("adr_missing_verification", rules)

    def test_adr_with_broken_verification_path_is_rejected(self):
        self.write("docs/adr/README.md", "| [ADR-0001](0001-sample.md) |\n")
        self.write(
            "docs/adr/0001-sample.md",
            "# ADR-0001\n\n## Verification\n\n- `tests/core/test_missing.py`\n",
        )
        rules = {v.rule for v in check.run_guards(self.root)}
        self.assertIn("adr_broken_reference", rules)

    def test_adr_with_valid_index_and_existing_test_passes(self):
        self.write("tests/core/test_ok.py", "import unittest\n")
        self.write("docs/adr/README.md", "| [ADR-0001](0001-sample.md) |\n")
        self.write(
            "docs/adr/0001-sample.md",
            "# ADR-0001\n\n## Verification\n\n- `tests/core/test_ok.py`\n",
        )
        self.assertEqual([], check.run_guards(self.root))


if __name__ == "__main__":
    unittest.main()
