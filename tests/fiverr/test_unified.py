"""Consistency between projections of the single Fiverr parser."""

from copy import deepcopy
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

from fl_curiosity.model import ParseError
from fl_curiosity.fiverr.internals import gig
from fl_curiosity.fiverr import parser
from fl_curiosity.fiverr.contracts import RAW, VERSION, read_json, write_json, save_artifact
from fl_curiosity.fiverr.db.gig_writer import _save_gig
from fl_curiosity.tests.paths import FIVERR_FIXTURES, REPO_ROOT, STATE_TESTS

URL = "https://www.fiverr.com/editor/video"


def detail(review):
    return {
        "general": {"gigId": 1, "sellerId": 2, "gigTitle": "Edit"},
        "seller": {"user": {"id": 2, "name": "editor"}},
        "reviews": {"gig_id": 1, "reviews": [{"id": 3, "gig_id": 1, **review}]},
        "gallery": {
            "slides": [
                {
                    "slide": {
                        "isWorkSample": True,
                        "media": {"pages": ["https://cdn.example/page.jpg"]},
                    }
                }
            ]
        },
    }


def capture(payload):
    return {
        "schema_version": VERSION,
        "kind": RAW,
        "ok": True,
        "acquisition_id": "consistency",
        "url": URL,
        "observed_at": "2026-11-23T00:00:00Z",
        "provider": "hub",
        "payload": payload,
    }


def listing():
    gig = {"gig_id": 1, "title": "Edit", "seller_name": "editor", "gig_url": URL, "price_i": 10}
    return {
        "listingQuery": "video",
        "listingAttributes": {"page": 1},
        "rawListingData": {"has_more": True, "next_page_offset": -21},
        "listings": [{"gigs": [gig, {**gig, "price_i": 20}]}],
    }


class UnifiedTests(unittest.TestCase):
    def test_rating_aliases_and_zero_agree_between_record_and_rows(self):
        for review, expected in [
            ({"rating": 0}, 0),
            ({"value": 0, "score": 5}, 0),
            ({"value": None, "score": 0, "rating": 5}, 0),
            ({"value": 5, "score": 1, "rating": 2}, 5),
        ]:
            with self.subTest(review=review):
                payload = detail(review)
                record = parser.parse(json.dumps(payload).encode(), URL, "detail").records[0]
                rows = gig._parse_gig(capture(payload))["tables"]
                self.assertEqual(record.data["normalized"]["reviews"][0]["rating"], expected)
                self.assertEqual(rows["reviews"][0]["rating"], expected)

    def test_pdf_reference_and_native_payload_survive_both_projections(self):
        payload = detail({"rating": 0})
        before = deepcopy(payload)
        record = parser.parse(json.dumps(payload).encode(), URL, "detail").records[0]
        parsed = gig._parse_gig(capture(payload))
        ref = record.data["normalized"]["media_references"][0]
        row = parsed["tables"]["media_links"][0]
        self.assertEqual(ref["url"], row["url"])
        self.assertEqual(ref["source_path"], "gallery.slides[0].slide.media.pages[0]")
        self.assertEqual(row["source_path"], "media.pages[0]")
        self.assertFalse(ref["downloaded"])
        self.assertFalse(record.data["all_original_media"])
        self.assertEqual(payload, before)
        self.assertEqual(parsed["raw"]["payload"], before)

    def test_repeated_positions_are_retained_before_record_deduplication(self):
        data = listing()
        body = json.dumps(data).encode()
        page = parser.parse(body, parser.start_url("video"))
        minimal = parser.parse_page(body, "video", 1)
        research = parser.parse_page_research(body, "video", 1)
        self.assertEqual(len(page.records), 1)
        self.assertEqual([r["source"]["price_i"] for r in minimal["gigs"]], [10, 20])
        self.assertEqual([r["position_on_page"] for r in research["gigs"]], [1, 2])
        self.assertEqual(
            [r["position_on_page"] for r in page.records[0].data["appearances"]], [1, 2]
        )
        self.assertEqual(
            [r["source"]["price_i"] for r in page.records[0].data["appearances"]], [10, 20]
        )
        self.assertEqual(
            parse_qs(urlsplit(page.followups[-1].url).query), {"query": ["video"], "page": ["2"]}
        )

    def test_next_page_ignores_incoming_and_server_offsets_but_keeps_filters(self):
        data = listing()
        data["listingAttributes"]["page"] = 2
        data["listingAttributes"]["offset"] = -20
        before = deepcopy(data)
        body = json.dumps(data).encode()
        for path in ("/search/gigs", "/categories/video/editing"):
            with self.subTest(path=path):
                url = (
                    parser.BASE
                    + path
                    + "?query=video&page=2&offset=-20&offset=47&page_size=48"
                    + "&sort=rating&filter=a&filter=b"
                )
                page = parser.parse(body, url)
                next_page = next(request for request in page.followups if request.kind == "listing")
                self.assertEqual(urlsplit(next_page.url).path, path)
                self.assertEqual(
                    parse_qs(urlsplit(next_page.url).query),
                    {
                        "query": ["video"],
                        "page": ["3"],
                        "page_size": ["48"],
                        "sort": ["rating"],
                        "filter": ["a", "b"],
                    },
                )
        research = parser.parse_page_research(body, "video", 2)
        self.assertEqual(research["context"]["offset"], -20)
        self.assertEqual(research["context"]["next_page_offset"], -21)
        self.assertEqual(data, before)

    def test_next_page_does_not_require_an_unused_server_offset(self):
        for offset in (None, "unavailable", False, []):
            with self.subTest(offset=offset):
                data = listing()
                data["rawListingData"]["next_page_offset"] = offset
                page = parser.parse(json.dumps(data).encode(), parser.start_url("video"))
                self.assertTrue(page.complete)
                self.assertEqual(
                    parse_qs(urlsplit(page.followups[-1].url).query),
                    {"query": ["video"], "page": ["2"]},
                )

    def test_wrong_query_and_foreign_seller_fail_at_all_entrypoints(self):
        body = json.dumps(listing()).encode()
        for call in [
            lambda: parser.parse(body, parser.start_url("different")),
            lambda: parser.parse_page(body, "different", 1),
            lambda: parser.parse_page_research(body, "different", 1),
        ]:
            with self.assertRaisesRegex(ParseError, "query_mismatch"):
                call()
        payload = detail({"rating": 0})
        payload["seller"]["user"]["name"] = "different"
        for call in [
            lambda: parser.parse(json.dumps(payload).encode(), URL, "detail"),
            lambda: gig.build_rows(payload, URL, "check"),
        ]:
            with self.assertRaisesRegex(ValueError, "seller_mismatch"):
                call()

    def test_api_pagination_items_supported_by_every_listing_projection(self):
        data = listing()
        items = data.pop("listings")[0]["gigs"]
        data.pop("listingAttributes")
        data.pop("rawListingData")
        data.update(
            items=items,
            appData={"pagination": {"page": 1, "total": 4, "page_size": 2, "offset": -4}},
        )
        body = json.dumps(data).encode()
        self.assertEqual(len(parser.parse(body, parser.start_url("video")).records), 1)
        self.assertEqual(len(parser.parse_page(body, "video", 1)["gigs"]), 2)
        research = parser.parse_page_research(body, "video", 1)
        self.assertEqual(len(research["gigs"]), 2)
        self.assertEqual(
            {
                key: research["context"][key]
                for key in ("num_found", "page_size", "offset", "next_page_offset")
            },
            {"num_found": 4, "page_size": 2, "offset": -4, "next_page_offset": -4},
        )
        self.assertEqual(research["page_metadata"]["pagination"], data["appData"]["pagination"])
        category = parser.parse_category(body, "/categories/video/editing", 1)
        self.assertEqual(category["next_offset"], -4)
        self.assertTrue(category["has_more"])

    def test_research_id_alias_does_not_weaken_minimal_source_contract(self):
        data = listing()
        for row in data["listings"][0]["gigs"]:
            row["gigId"] = row.pop("gig_id")
        body = json.dumps(data).encode()
        self.assertEqual(len(parser.parse_page_research(body, "video", 1)["gigs"]), 2)
        with self.assertRaisesRegex(parser.PageError, "missing_field:.*gig_id"):
            parser.parse_page(body, "video", 1)

    def test_optional_recommendations_cannot_block_primary_listing_contracts(self):
        for malformed in [
            [],
            False,
            {"buckets": {}},
            {"buckets": [None]},
            {"buckets": [{"gig": {"gig_id": 9}}]},
        ]:
            with self.subTest(modalities=malformed):
                data = listing()
                data["listings"][0]["choiceModalities"] = malformed
                body = json.dumps(data).encode()
                self.assertEqual(len(parser.parse_page(body, "video", 1)["gigs"]), 2)
                self.assertEqual(
                    len(parser.parse_category(body, "/categories/video/editing", 1)["gigs"]), 2
                )
                self.assertEqual(len(parser.parse(body, parser.start_url("video")).records), 1)
                with self.assertRaises(parser.PageError):
                    parser.parse_page_research(body, "video", 1)

    def test_falsey_wrong_objects_are_not_optional_absence(self):
        for field in ("seller", "seller_user", "reviews", "gallery"):
            for wrong in ([], False, 0, ""):
                with self.subTest(field=field, value=wrong):
                    payload = detail({"value": 0})
                    if field == "seller_user":
                        payload["seller"]["user"] = wrong
                    else:
                        payload[field] = wrong
                    for call in [
                        lambda: gig.build_rows(payload, URL, "invalid"),
                        lambda: parser.parse(json.dumps(payload).encode(), URL, "detail"),
                    ]:
                        with self.assertRaisesRegex(ValueError, "invalid_" + field):
                            call()

    def test_full_rows_keep_absolute_url_and_scalar_media_contracts(self):
        payload = detail({"value": 0})
        for address in (None, "", "/editor/video", URL + "?tracking=1", URL + "#media"):
            with self.subTest(url=address), self.assertRaisesRegex(ValueError, "invalid_gig_url"):
                gig.build_rows(payload, address, "invalid")
        for field in ("src", "thumbnail", "videoSrc", "stream_url"):
            for wrong in ([], {}, False, 0):
                with self.subTest(field=field, value=wrong):
                    payload["gallery"]["slides"][0]["slide"][field] = wrong
                    with self.assertRaisesRegex(ValueError, "invalid_media_url"):
                        gig.build_rows(payload, URL, "invalid")
                    del payload["gallery"]["slides"][0]["slide"][field]

    def test_full_rows_preserve_empty_media_values_without_creating_links(self):
        payload = detail({"value": 0})
        slide = payload["gallery"]["slides"][0]["slide"]
        slide["thumbnail"] = ""
        slide["media"]["original"] = ""
        slide["media"]["pages"].insert(0, "")

        rows = gig.build_rows(payload, URL, "empty-media")
        self.assertEqual(json.loads(rows["media"][0]["raw_json"]), slide)
        self.assertEqual([row["source_path"] for row in rows["media_links"]], ["media.pages[1]"])

        slide["media"]["original"] = "/invalid-relative-url"
        with self.assertRaisesRegex(ValueError, "invalid_media_url"):
            gig.build_rows(payload, URL, "invalid-media")

    def test_v1_artifact_replay_preserves_file_and_database_then_new_version_uses_new_acquisition(
        self,
    ):
        state = STATE_TESTS
        state.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=state) as directory:
            root = Path(directory)
            raw = capture(detail({"rating": 0}))
            source = root / "raw.json"
            write_json(source, raw)
            # Frozen v1 interpretation: the native `rating` alias was not projected.
            legacy = gig._parse_gig(raw)
            legacy["parser_version"] = 1
            legacy["tables"]["reviews"][0]["rating"] = None
            path = save_artifact(root / "parsed/gig.json", legacy, "parsed")
            before = path.read_bytes()
            database = root / "history.sqlite"
            self.assertTrue(_save_gig(legacy, database)["added"])
            self.assertEqual(gig.parse_gig(source, root / "parsed/gig.json"), path)
            self.assertEqual(path.read_bytes(), before)
            self.assertFalse(_save_gig(read_json(path), database)["added"])
            # A missing old artifact cannot silently reinterpret an immutable DB row.
            reparsed = read_json(gig.parse_gig(source, root / "other/gig.json"))
            self.assertEqual(reparsed["parser_version"], parser.GIG_PARSER_VERSION)
            with self.assertRaisesRegex(ValueError, "parsed_replay_mismatch"):
                _save_gig(reparsed, database)
            raw["acquisition_id"] = "fresh"
            write_json(source, raw)
            fresh = read_json(gig.parse_gig(source, root / "parsed/gig.json"))
            self.assertEqual(fresh["parser_version"], parser.GIG_PARSER_VERSION)
            self.assertEqual(fresh["tables"]["reviews"][0]["rating"], 0)
            self.assertTrue(_save_gig(fresh, database)["added"])
            with closing(sqlite3.connect(database)) as db:
                self.assertEqual(
                    db.execute(
                        "SELECT observation_id,rating FROM reviews ORDER BY observation_id"
                    ).fetchall(),
                    [("consistency", None), ("fresh", 0.0)],
                )
            tampered = read_json(path)
            tampered["tables"]["gigs"][0]["title"] = "tampered"
            write_json(path, tampered)
            raw["acquisition_id"] = "consistency"
            write_json(source, raw)
            with self.assertRaisesRegex(ValueError, "artifact_already_exists_with_different_data"):
                gig.parse_gig(source, root / "parsed/gig.json")

    def test_real_pdf_and_all_ratings_match_relational_rows(self):
        raw = json.loads((FIVERR_FIXTURES / "pdf-gig.json").read_bytes())
        record = parser.parse(json.dumps(raw["payload"]).encode(), raw["url"], "detail").records[0]
        rows = gig._parse_gig(raw)["tables"]
        self.assertEqual(
            [r["rating"] for r in record.data["normalized"]["reviews"]],
            [r["rating"] for r in rows["reviews"]],
        )
        self.assertTrue(any(r["source_path"] == "media.pages[0]" for r in rows["media_links"]))
        self.assertTrue(
            any(
                r["source_path"].endswith(".media.pages[0]")
                for r in record.data["normalized"]["media_references"]
            )
        )

    def test_retired_implementations_are_removed(self):
        from fl_curiosity import fiverr

        self.assertIs(fiverr.parse, parser.parse)
        root = REPO_ROOT / "fiverr"
        for path in [
            root / "adapter.py",
            root / "fiverr_gig_parser.py",
            root / "fiverr_category_parser.py",
            root.parent / "fiverr_fields.py",
        ]:
            self.assertFalse(path.exists(), path)


if __name__ == "__main__":
    unittest.main()
