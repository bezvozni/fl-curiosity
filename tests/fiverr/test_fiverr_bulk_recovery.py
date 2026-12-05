from datetime import datetime, timezone, timedelta
from pathlib import Path
import sqlite3
from contextlib import closing
from unittest.mock import Mock, patch
from fl_curiosity.tests.fiverr.test_fiverr_bulk_details import BulkTests
from fl_curiosity.fiverr.internals.gig_loader import load_gig
from fl_curiosity.fiverr.contracts import read_json, write_json
from fl_curiosity.fiverr.internals.bulk_recovery import recover_rate_limit, retry_time


class RecoveryTests(BulkTests):
    def blocked(self, n=2, budget=4):
        cfg, items = self.config(n=n, budget=budget)
        cfg["workers"] = 1
        result = self.run_bulk(
            cfg,
            items,
            requester=Mock(
                return_value=Mock(
                    status_code=429,
                    text='{"status":"failed","message":"Requests for this page type are temporarily limited. Please try again later."}',
                    headers={},
                )
            ),
        )
        return cfg, items, result

    def loader(self, *args):
        return load_gig(
            *args, requester=self.requester, credential_loader=Mock(return_value="TEST")
        )

    def test_one_probe_commits_real_gig_and_resumes_remaining_items(self):
        cfg, items, result = self.blocked(n=3)
        wait = Mock(return_value=True)
        recovery = recover_rate_limit(cfg, self.root / "run", result, loader=self.loader, wait=wait)
        self.assertTrue(recovery["recovered"], recovery)
        self.assertEqual(self.calls, 1)
        wait.assert_called_once()
        event = read_json(recovery["event_file"])
        self.assertTrue(Path(event["original_state"]["raw_file"]).exists())
        again = self.run_bulk(cfg, items, requester=self.requester)
        self.assertTrue(again["finished"])
        self.assertFalse(again["complete"])
        self.assertEqual(again["failed_gigs"], 1)
        self.assertIsNone(again["error"])
        self.assertEqual(again["requests_reserved"], 3)
        with closing(sqlite3.connect(cfg["database"])) as db:
            self.assertEqual(db.execute("select count(*) from gigs").fetchone()[0], 2)
            self.assertEqual(db.execute("pragma foreign_key_check").fetchall(), [])

    def test_unsuccessful_probe_is_not_repaid_on_restart(self):
        cfg, items, result = self.blocked()
        request = Mock(return_value=Mock(status_code=429, text="limited again", headers={}))

        def loader(*args):
            return load_gig(*args, requester=request, credential_loader=Mock(return_value="TEST"))

        a = recover_rate_limit(
            cfg, self.root / "run", result, loader=loader, wait=Mock(return_value=True)
        )
        b = recover_rate_limit(
            cfg, self.root / "run", result, loader=loader, wait=Mock(return_value=True)
        )
        self.assertFalse(a["recovered"])
        self.assertFalse(b["recovered"])
        self.assertEqual(request.call_count, 1)
        self.assertEqual(len(list((self.root / "run/attempts").glob("*.json"))), 2)

    def test_budget_and_stop_file_prevent_probe(self):
        cfg, items, result = self.blocked(n=2, budget=1)
        loader = Mock()
        a = recover_rate_limit(
            cfg, self.root / "run", result, loader=loader, wait=Mock(return_value=False)
        )
        self.assertEqual(a["reason"], "stopped_by_file")
        loader.assert_not_called()
        b = recover_rate_limit(
            cfg, self.root / "run", result, loader=loader, wait=Mock(return_value=True)
        )
        self.assertEqual(b["reason"], "request_budget_exhausted")
        loader.assert_not_called()

    def test_recurring_limit_requires_real_progress_between_probes(self):
        cfg, items, result = self.blocked(n=4, budget=6)
        first = recover_rate_limit(
            cfg, self.root / "run", result, loader=self.loader, wait=Mock(return_value=True)
        )
        self.assertTrue(first["recovered"])
        second = self.run_bulk(
            cfg,
            items,
            requester=Mock(return_value=Mock(status_code=429, text="limited", headers={})),
        )
        probe = Mock()
        last = recover_rate_limit(
            cfg, self.root / "run", second, loader=probe, wait=Mock(return_value=True)
        )
        self.assertEqual(last["reason"], "rate_limit_recurred_before_20_new_gigs")
        probe.assert_not_called()

    def test_resumed_old_limit_is_not_a_recurrence(self):
        cfg, items, result = self.blocked(n=4, budget=6)
        self.assertTrue(
            recover_rate_limit(
                cfg, self.root / "run", result, loader=self.loader, wait=Mock(return_value=True)
            )["recovered"]
        )
        second = self.run_bulk(
            cfg,
            items,
            requester=Mock(return_value=Mock(status_code=429, text="limited", headers={})),
        )
        # A day later the resume replays the saved 429 without network.
        failed = [read_json(p) for p in (self.root / "run/state").glob("*.json")]
        failed = [
            s for s in failed if s.get("state") == "failed" and not s.get("deferred_after_control")
        ]
        self.assertEqual(len(failed), 1)
        raw = read_json(failed[0]["raw_file"])
        old = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        raw["observed_at"] = old
        raw["transport"]["finished_at"] = old
        write_json(failed[0]["raw_file"], raw)
        before = self.calls
        again = recover_rate_limit(
            cfg, self.root / "run", second, loader=self.loader, wait=Mock(return_value=True)
        )
        self.assertTrue(again["recovered"], again)
        self.assertEqual(self.calls - before, 1)
        self.assertTrue(
            read_json(self.root / "run/state" / f"{failed[0]['index']:06d}.json").get(
                "deferred_after_control"
            )
        )

    def test_retry_after_and_minimum_pause(self):
        start = datetime(2026, 10, 5, tzinfo=timezone.utc)
        raw = {"observed_at": start.isoformat(), "transport": {"headers": {"retry-after": "600"}}}
        self.assertEqual(retry_time(raw), start + timedelta(seconds=600))
        raw["transport"]["headers"]["retry-after"] = "1"
        self.assertEqual(retry_time(raw), start + timedelta(seconds=120))

    def test_public_bulk_file_uses_recovery_policy(self):
        from fl_curiosity.fiverr.internals.bulk_details import bulk_file, run_bulk as real_run
        from fl_curiosity.fiverr.internals import bulk_details as bulk
        from fl_curiosity.tests.fiverr.test_fiverr_modules import URL

        cards = self.root / "public-cards.json"
        write_json(
            cards, [{"gig_id": 284708838 + i, "details_url": URL + str(i)} for i in range(3)]
        )
        request = {
            "collection_id": "public-recovery",
            "input_cards": str(cards),
            "run_directory": str(self.root / "run"),
            "max_gigs": 3,
            "max_requests": 3,
            "workers": 1,
            "database": str(self.root / "public.sqlite"),
            "source_history": "Regression: recover next item with evidence and keep failed URL",
        }
        write_json(self.root / "run/execution.json", {"recover_429": True})
        inp = self.root / "input.json"
        out = self.root / "out.json"
        write_json(inp, request)

        def response(url, *args):
            if url == URL + "0":
                return Mock(status_code=429, text="limited page", headers={})
            return self.requester(url, *args)

        async def run(config, values, directory):
            return await real_run(
                config,
                values,
                directory,
                requester=response,
                credential_loader=Mock(return_value="TEST"),
            )

        with (
            patch.object(bulk, "run_bulk", side_effect=run),
            patch(
                "fl_curiosity.fiverr.internals.bulk_recovery.recover_rate_limit",
                side_effect=lambda c, d, r: recover_rate_limit(
                    c, d, r, loader=self.loader, wait=Mock(return_value=True)
                ),
            ),
        ):
            bulk_file(inp, out)
        result = read_json(out)
        self.assertTrue(result["finished"])
        self.assertEqual(result["saved_gigs"], 2)
        self.assertEqual(result["failed_gigs"], 1)
        self.assertIsNone(result["error"])
        old = read_json(self.root / "run/state/000000.json")
        self.assertTrue(Path(old["deferred_after_control"]).exists())
