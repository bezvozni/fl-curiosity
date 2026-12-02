from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from fl_parsing.fiverr import fiverr_observations as store
from fl_parsing.fiverr.fiverr_producer_registry import register_parser


class ProducerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "db.sqlite"

    def test_parser_registered_before_observation_and_child_rows_are_traceable(self):
        with store.connection(self.db) as db, db:
            sid = store.ensure_source(
                db,
                "category_listing",
                "/categories/video-animation/video-editing",
                provenance_description="Chosen by user to study editing offers",
            )
            store.ensure_run(db, "run", sid, "category", {"collection_id": "collection"})
            oid, _ = store.append_observation(
                db, sid, "category_page", {}, observed_at="2026-10-02", run_id="run"
            )
            store.put_card(
                db,
                oid,
                {
                    "gig_id": 1,
                    "title": "Video",
                    "seller_name": "seller",
                    "details_url": "https://www.fiverr.com/seller/video",
                    "source": {},
                    "field_profile": "minimal-v1",
                },
                "card",
            )
            row = db.execute(
                "select context_source_id,program_key,origin_family from gig_provenance"
            ).fetchone()
            self.assertEqual(row, (sid, "fiverr_categories", "parsing"))
            self.assertEqual(db.execute("pragma foreign_key_check").fetchall(), [])

    def test_dataset_is_not_misrepresented_as_our_live_scraper(self):
        with store.connection(self.db) as db, db:
            sid = store.ensure_source(
                db,
                "external_dataset",
                "archive",
                provenance_description="Downloaded archive for market research; original collector unknown",
            )
            oid, _ = store.append_observation(
                db, sid, "legacy_item_observation", {}, observed_at=None
            )
            self.assertEqual(
                db.execute(
                    "select producer_source_id,origin_family,observed_at from observation_provenance where observation_id=?",
                    (oid,),
                ).fetchone(),
                (sid, "downloaded_dataset", None),
            )

    def test_unknown_parser_is_rejected_until_registered(self):
        with store.connection(self.db) as db, db:
            sid = store.ensure_source(
                db, "custom_context", "test", provenance_description="Test custom parser context"
            )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "producer_not_registered"):
                store.ensure_run(db, "custom", sid, "unknown_kind", {})
            with self.assertRaisesRegex(sqlite3.IntegrityError, "producer_not_registered"):
                store.ensure_run(db, "typo", sid, "category", {"producer_key": "mistyped_parser"})
            producer = register_parser(
                db,
                "custom_parser",
                "custom.py",
                "Custom parser",
                "Collect publicly available test cards for research",
            )
            store.ensure_run(db, "custom", sid, "unknown_kind", {"producer_key": "custom_parser"})
            oid, _ = store.append_observation(
                db, sid, "custom_data", {}, observed_at=None, run_id="custom"
            )
            self.assertEqual(
                db.execute(
                    "select producer_source_id from observation_producers where observation_id=?",
                    (oid,),
                ).fetchone()[0],
                producer,
            )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "Append-only"):
                db.execute("DELETE FROM observation_producers WHERE observation_id=?", (oid,))


if __name__ == "__main__":
    unittest.main()
