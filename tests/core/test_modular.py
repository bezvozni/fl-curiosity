"""Integration boundaries restored alongside the original platform modules."""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fl_curiosity.tests.paths import FREELANCEHUNT_FIXTURES, STATE_TESTS
from fl_curiosity.freelancehunt import api_resources
from fl_curiosity.model import ParseError


class ModularTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "requires Windows file sharing semantics")
    def test_atomic_json_recovers_when_windows_reader_releases_destination(self):
        from fl_curiosity.artifacts import write_json

        directory = STATE_TESTS
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory) as temporary:
            target = Path(temporary) / "schedule.json"
            write_json(target, {"generation": 1})
            reader = target.open("rb")
            try:
                with patch(
                    "fl_curiosity.artifacts.time.sleep", side_effect=lambda _: reader.close()
                ):
                    write_json(target, {"generation": 2})
            finally:
                reader.close()
            self.assertEqual(json.loads(target.read_bytes()), {"generation": 2})

    def test_atomic_json_retries_only_transient_windows_replace_failures(self):
        from fl_curiosity.artifacts import write_json

        directory = STATE_TESTS
        directory.mkdir(parents=True, exist_ok=True)
        replace = Path.replace
        for code in (5, 32, 33):
            with (
                self.subTest(winerror=code),
                tempfile.TemporaryDirectory(dir=directory) as temporary,
            ):
                target = Path(temporary) / "schedule.json"
                write_json(target, {"generation": 1})
                failure = PermissionError("temporary destination sharing conflict")
                failure.winerror = code
                attempts = []

                def publish(source, destination):
                    attempts.append(source)
                    if len(attempts) == 1:
                        self.assertEqual(json.loads(target.read_bytes()), {"generation": 1})
                        raise failure
                    return replace(source, destination)

                with (
                    patch("pathlib.Path.replace", publish),
                    patch("fl_curiosity.artifacts.time.sleep"),
                ):
                    write_json(target, {"generation": 2})
                self.assertEqual(json.loads(target.read_bytes()), {"generation": 2})
                self.assertEqual(len(set(attempts)), 1)
                self.assertEqual(list(Path(temporary).iterdir()), [target])

    def test_atomic_json_persistent_or_unrelated_failure_preserves_previous_checkpoint(self):
        from fl_curiosity.artifacts import write_json

        directory = STATE_TESTS
        directory.mkdir(parents=True, exist_ok=True)
        for code in (5, 87, None):
            with (
                self.subTest(winerror=code),
                tempfile.TemporaryDirectory(dir=directory) as temporary,
            ):
                target = Path(temporary) / "schedule.json"
                write_json(target, {"generation": 1})
                failure = PermissionError("unavailable destination")
                if code is not None:
                    failure.winerror = code
                with (
                    patch("pathlib.Path.replace", side_effect=failure) as replace,
                    patch("fl_curiosity.artifacts.time.sleep") as sleep,
                    self.assertRaises(PermissionError),
                ):
                    write_json(target, {"generation": 2})
                if code == 5:
                    self.assertGreater(replace.call_count, 1)
                    self.assertLessEqual(replace.call_count, 10)
                    self.assertLessEqual(sum(call.args[0] for call in sleep.call_args_list), 1)
                else:
                    self.assertEqual(replace.call_count, 1)
                    sleep.assert_not_called()
                self.assertEqual(json.loads(target.read_bytes()), {"generation": 1})
                self.assertEqual(list(Path(temporary).iterdir()), [target])

    def test_atomic_json_temporary_file_is_not_visible_to_json_readers(self):
        from fl_curiosity.artifacts import write_json

        directory = STATE_TESTS
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=directory) as temporary:
            root = Path(temporary)
            target = root / "attempt.json"
            write_json(target, {"value": 1})
            replace = Path.replace

            def publish(source, destination):
                self.assertEqual(list(root.glob("*.json")), [target])
                self.assertEqual(json.loads(target.read_bytes()), {"value": 1})
                return replace(source, destination)

            with patch("pathlib.Path.replace", publish):
                write_json(target, {"value": 2})
            self.assertEqual(json.loads(target.read_bytes()), {"value": 2})

    def test_real_api_resources_retain_all_native_fields(self):
        paths = list((FREELANCEHUNT_FIXTURES / "api-samples").glob("*.json"))
        self.assertEqual(len(paths), 8)
        for path in paths:
            with self.subTest(file=path.name):
                raw = json.loads(path.read_bytes())
                records = api_resources.parse(path.read_bytes(), raw["links"]["self"]).records
                self.assertEqual(
                    [r.data for r in records],
                    raw["data"] if isinstance(raw["data"], list) else [raw["data"]],
                )

    def test_upwork_api_import_preserves_zero_and_unknown_native_fields(self):
        from fl_curiosity.upwork.api import import_response, connect
        from contextlib import closing

        with tempfile.TemporaryDirectory(dir=STATE_TESTS) as temp:
            root = Path(temp)
            source = root / "api.json"
            database = root / "api.sqlite"
            item = {"uid": "~001", "budget": {"fixedBudget": 0}, "extra": {"retained": True}}
            source.write_text(json.dumps([item]), encoding="utf-8")
            self.assertFalse(import_response(source, database)["network"])
            with closing(connect(database)) as db:
                budget, raw = db.execute("SELECT fixed_budget,raw_json FROM upwork_job").fetchone()
                self.assertEqual(budget, 0)
                self.assertEqual(json.loads(raw), item)

    def test_api_resource_keeps_zero_and_rejects_other_identity(self):
        raw = {
            "data": {
                "type": "employer",
                "id": 31,
                "attributes": {"login": "client", "rating": 0},
                "relationships": {"reviews": {"data": []}},
            }
        }
        record = api_resources.parse(
            json.dumps(raw).encode(), api_resources.BASE + "/employers/31"
        ).records[0]
        self.assertEqual(record.data, raw["data"])
        with self.assertRaisesRegex(ParseError, "identity_mismatch"):
            api_resources.parse(json.dumps(raw).encode(), api_resources.BASE + "/employers/32")

    def test_shot_database_does_not_accept_common_store(self):
        from fl_curiosity.store import Store
        from fl_curiosity.freelancehunt.legacy.save_files import prepare_database

        with tempfile.TemporaryDirectory(dir=STATE_TESTS) as temp:
            path = Path(temp) / "marketplaces.sqlite"
            store = Store(path)
            store.close()
            with self.assertRaisesRegex(ValueError, "separate Freelancehunt"):
                prepare_database(path)


if __name__ == "__main__":
    unittest.main()
