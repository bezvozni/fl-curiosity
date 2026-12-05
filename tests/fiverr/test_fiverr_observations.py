from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fl_curiosity.fiverr.db import observations as store
from fl_curiosity.fiverr.internals import search
from fl_curiosity.fiverr.db.observations import record_external_gig
from fl_curiosity.tests.fiverr.test_fiverr_search import html
from fl_curiosity.tests.paths import FIVERR_FIXTURES

BASE = FIVERR_FIXTURES


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.db = self.root / "catalog.sqlite"

    def sql(self, sql, params=()):
        with closing(sqlite3.connect(self.db)) as db:
            return db.execute(sql, params).fetchall()

    def page(self, number=1, at="2026-10-01T10:00:00+00:00"):
        gig = {
            "gig_id": 7,
            "title": "A gig",
            "seller_name": "editor",
            "gig_url": "/editor/a-gig",
            "seller_id": 42,
            "category_id": 20,
            "price_i": 2000,
            "future_field": [None, 0],
        }
        data = search.parse_page_research(
            html(page=number, gigs=[gig, gig]), "video editing", number
        )
        data["fetched_at"] = at
        return data

    def save(self, name="one", pages=None, status=None):
        cfg = {
            "query": "video editing",
            "provider": "scraperapi",
            "created_at": "2026-10-01T10:00:00+00:00",
        }
        pages = {1: self.page()} if pages is None else pages
        status = status or {
            "complete": True,
            "stop_reason": "user_limit",
            "pages_collected": sorted(pages),
        }
        return store.persist_run(self.db, self.root / name, cfg, pages, status)

    def detail(self, payload=None, at="2026-10-01T09:11:25+00:00", acquisition_id=None):
        audit = BASE / "gig-audits" / "20261001T091125Z-video-editor"
        payload = (
            json.loads((audit / "page-data.json").read_text(encoding="utf-8"))
            if payload is None
            else payload
        )
        report = json.loads((audit / "request-report.json").read_text(encoding="utf-8"))
        return store.persist_detail(
            self.db,
            payload,
            url=report["url"],
            fetched_at=at,
            provider="scraperapi",
            acquisition_id=acquisition_id,
        )

    def test_identical_gigs_and_dates_in_independent_acquisitions_are_not_merged(self):
        self.save("one")
        self.save("two")
        self.assertEqual(self.sql("SELECT count(*) FROM gigs"), [(4,)])
        self.assertEqual(self.sql("SELECT count(DISTINCT gig_id) FROM gigs"), [(1,)])
        self.assertEqual(self.sql("SELECT count(DISTINCT row_id) FROM gigs"), [(4,)])
        self.assertEqual(self.sql("SELECT count(*) FROM sellers"), [(4,)])
        self.assertEqual(self.sql("SELECT count(*) FROM categories"), [(4,)])

    def test_distinct_dates_preserve_unchanged_data_and_price_change(self):
        a = self.detail(acquisition_id="a")
        payload = json.loads(
            self.sql("SELECT payload_json FROM observations WHERE observation_id=?", (a,))[0][0]
        )
        self.detail(payload, "2026-10-02T09:00:00+00:00", "b")
        payload["packages"]["packageList"][0]["price"] = 3000
        self.detail(payload, "2026-10-03T09:00:00+00:00", "c")
        self.assertEqual(
            self.sql(
                "SELECT json_extract(g.packages_json,'$.packageList[0].price') FROM gigs g JOIN observations o USING(observation_id) ORDER BY o.observed_at"
            ),
            [(2000,), (2000,), (3000,)],
        )
        self.assertEqual(self.sql("SELECT count(*) FROM reviews"), [(15,)])
        self.assertEqual(
            self.sql("SELECT count(*) FROM media WHERE scope IN ('gig_gallery','delivered_work')"),
            [(21,)],
        )
        self.assertEqual(self.sql("SELECT count(*) FROM media"), [(60,)])

    def test_replay_of_one_saved_acquisition_is_idempotent_but_mutation_fails(self):
        self.save()
        self.save()
        self.assertEqual(self.sql("SELECT count(*) FROM gigs"), [(2,)])
        changed = self.page()
        changed["gigs"][0]["title"] = "Changed"
        with self.assertRaises(ValueError):
            self.save(pages={1: changed})
        self.assertEqual(self.sql("SELECT DISTINCT title FROM gigs"), [("A gig",)])
        self.detail(acquisition_id="detail")
        self.detail(acquisition_id="detail")
        self.assertEqual(
            self.sql("SELECT count(*) FROM observations WHERE kind='gig_detail'"), [(1,)]
        )

    def test_all_active_tables_reject_updates_and_deletes(self):
        self.save()
        self.detail(acquisition_id="a")
        with store.connection(self.db) as db:
            tables = [
                r[0]
                for r in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            ]
            for table in tables:
                cols = db.execute(f"PRAGMA table_info({table})").fetchall()
                key = cols[0][1]
                # Empty tables still have both immutable triggers installed.
                self.assertEqual(
                    db.execute(
                        "SELECT count(*) FROM sqlite_master WHERE type='trigger' AND tbl_name=? AND (sql LIKE '%BEFORE UPDATE%' OR sql LIKE '%BEFORE DELETE%')",
                        (table,),
                    ).fetchone(),
                    (2,),
                )
                if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    with self.assertRaises(sqlite3.IntegrityError):
                        db.execute(f"UPDATE {table} SET {key}={key}")
                    with self.assertRaises(sqlite3.IntegrityError):
                        db.execute(f"DELETE FROM {table}")

    def test_every_entity_record_has_one_source_and_load_time(self):
        self.save()
        self.detail(acquisition_id="d")
        self.assertEqual(
            self.sql(
                "SELECT count(*) FROM record_sources WHERE source_id IS NULL OR loaded_at IS NULL"
            ),
            [(0,)],
        )
        self.assertEqual(
            self.sql(
                "SELECT table_name,record_id FROM record_sources GROUP BY 1,2 HAVING count(*)!=1"
            ),
            [],
        )
        self.assertEqual(self.sql("PRAGMA foreign_key_check"), [])

    def test_state_changes_are_events_and_speculation_is_not_deleted(self):
        self.save(
            pages={1: self.page(), 2: self.page(2)},
            status={"complete": False, "stop_reason": "running", "pages_collected": [1, 2]},
        )
        self.save(
            pages={1: self.page(), 2: self.page(2)},
            status={"complete": True, "stop_reason": "source_end", "pages_collected": [1]},
        )
        self.assertEqual(self.sql("SELECT count(*) FROM run_events"), [(2,)])
        self.assertEqual(self.sql("SELECT count(*) FROM gigs"), [(4,)])
        self.assertEqual(
            self.sql("SELECT DISTINCT page,included FROM query_gigs ORDER BY page"),
            [(1, 1), (2, 0)],
        )

    def test_failed_normalization_rolls_back_all_rows(self):
        with patch.object(store, "put_card", side_effect=sqlite3.OperationalError("full disk")):
            with self.assertRaises(sqlite3.OperationalError):
                self.save()
        # Registered programs survive initialization; failed acquisition origins and data do not.
        self.assertEqual(
            self.sql("SELECT count(*) FROM sources WHERE source_type!='parser'"), [(0,)]
        )
        for table in ("gigs", "observations", "collection_runs", "run_events"):
            self.assertEqual(self.sql("SELECT count(*) FROM " + table), [(0,)])
        self.save()
        self.assertEqual(self.sql("SELECT count(*) FROM gigs"), [(2,)])

    def test_concurrent_runs_do_not_merge_and_have_no_orphan_rows(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(self.save, ["one", "two"]))
        self.assertEqual(self.sql("SELECT count(*) FROM gigs"), [(4,)])
        self.assertEqual(self.sql("PRAGMA foreign_key_check"), [])

    def test_fiverr_search_never_changes_detail_and_missing_packages_stay_unknown(self):
        oid = self.detail(acquisition_id="a")
        original = self.sql("SELECT raw_json FROM gigs WHERE observation_id=?", (oid,))
        payload = json.loads(original[0][0])
        del payload["packages"]
        self.detail(payload, "2026-10-02", "b")
        self.save()
        self.assertEqual(
            self.sql("SELECT raw_json FROM gigs WHERE observation_id=?", (oid,)), original
        )
        self.assertEqual(
            self.sql("SELECT packages_json FROM gigs WHERE observation_id='b'"), [(None,)]
        )

    def test_foreign_review_cannot_be_attached(self):
        audit = BASE / "gig-audits" / "20261001T091125Z-video-editor" / "page-data.json"
        payload = json.loads(audit.read_text(encoding="utf-8"))
        payload["reviews"]["reviews"][0]["gig_id"] = 999
        with self.assertRaises(ValueError):
            self.detail(payload)
        self.assertEqual(self.sql("SELECT count(*) FROM observations"), [(0,)])

    def test_external_sources_keep_repeated_ids_and_unknown_observation_dates(self):
        with store.connection(self.db) as db, db:
            sid = store.ensure_source(
                db,
                "external_dataset",
                "test",
                provenance_description="Fixture for append-only import tests.",
            )
            record_external_gig(db, sid, 7, "batch1:row1", {"title": "Imported"})
            record_external_gig(db, sid, 7, "batch2:row1", {"title": "Imported"})
            record_external_gig(db, sid, 7, "batch1:row1", {"title": "Imported"})
            with self.assertRaises(ValueError):
                record_external_gig(db, sid, 8, "batch1:row1", {"title": "Imported"})
        self.assertEqual(self.sql("SELECT count(*) FROM gigs"), [(2,)])
        self.assertEqual(self.sql("SELECT DISTINCT observed_at FROM observations"), [(None,)])

    def test_real_search_page_round_trip(self):
        file = BASE / "scraperapi-probes" / "20260930T130452Z" / "response.sanitized.html"
        page = search.parse_page_research(file.read_text(encoding="utf-8"), "video editing", 1)
        self.save(pages={1: page})
        stored = [
            json.loads(r[0])
            for r in self.sql(
                "SELECT g.raw_json FROM gigs g JOIN search_hits h ON h.gig_row_id=g.row_id WHERE h.section='search' ORDER BY h.position_on_page"
            )
        ]
        self.assertEqual(stored, page["gigs"])

    def test_real_v5_migration_preserves_every_old_record_and_all_search_hits(self):
        import os

        legacy = os.environ.get("PARSER_LEGACY_ROOT")
        if not legacy:
            self.skipTest("Set PARSER_LEGACY_ROOT for the full historical migration regression")
        backup = (
            Path(legacy)
            / "earnings/2026-11-21-parsing-from-c-captcha/payload/fiverr/current/schema-checks/20261001-v6/fiverr-before-v6.sqlite"
        )
        with (
            closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)) as old,
            closing(sqlite3.connect(self.db)) as dest,
        ):
            old.backup(dest)
        store.initialize(self.db)
        with (
            closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)) as old,
            closing(sqlite3.connect(self.db)) as new,
        ):
            for (table,) in old.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                self.assertEqual(
                    set(old.execute("SELECT * FROM " + table)),
                    set(new.execute("SELECT * FROM legacy_v5_" + table)),
                    table,
                )
            hits = old.execute("SELECT count(*) FROM search_hits").fetchone()[0]
            extra = old.execute("SELECT count(*) FROM search_supplementary_hits").fetchone()[0]
            details = old.execute("SELECT count(*) FROM gig_snapshots").fetchone()[0]
            self.assertEqual(
                new.execute("SELECT count(*) FROM gigs").fetchone(), (hits + extra + details,)
            )
            self.assertEqual(new.execute("PRAGMA integrity_check").fetchall(), [("ok",)])
            self.assertEqual(new.execute("PRAGMA foreign_key_check").fetchall(), [])
            for rid, cfg, status in old.execute(
                "SELECT run_id,config_json,status_json FROM search_runs"
            ):
                pages = {
                    p: json.loads(raw)
                    for p, raw in old.execute(
                        "SELECT page,payload_json FROM search_pages WHERE run_id=?", (rid,)
                    )
                }
                config = json.loads(cfg)
                config["run_id"] = rid
                store.persist_run(self.db, self.root / "replay", config, pages, json.loads(status))
            self.assertEqual(
                new.execute("SELECT count(*) FROM gigs").fetchone(), (hits + extra + details,)
            )


if __name__ == "__main__":
    unittest.main()
