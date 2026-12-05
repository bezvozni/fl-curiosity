"""The six discovery calls use one result and never own a database or crawl loop."""

import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from fl_curiosity.fiverr.shot import FiverrDiscovery
from fl_curiosity.fiverr.parsing.listing import parse_listing
from fl_curiosity.fiverr.parsing.related import parse_related
from fl_curiosity.fiverr.parsing.seller import parse_seller
from fl_curiosity.gateway import GatewayError
from fl_curiosity.model import BlockedError, ParseError
from fl_curiosity.transport import HTTPFailure

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/fiverr/discovery"
SELLER = "https://www.fiverr.com/user134"
GIG = SELLER + "/master-your-song-in-1-day"
CATEGORY = "https://www.fiverr.com/categories/programming-tech/website-development?page=1"
SEARCH = "https://www.fiverr.com/search/gigs?query=wordpress&page=1"


def fixture(name):
    return json.loads((FIXTURES / (name + ".json")).read_text(encoding="utf-8"))


def html(data, canonical=None):
    link = f'<link rel="canonical" href="{canonical}">' if canonical else ""
    return (
        link
        + '<script id="perseus-initial-props" type="application/json">'
        + json.dumps(data)
        + "</script>"
    ).encode()


class Sources(unittest.TestCase):
    def sdk(self, body, *, status=200, effective=None):
        calls = []

        def fetch(url):
            calls.append(url)
            return {"status": status, "content": body, "url": effective or url}

        return FiverrDiscovery(fetch=fetch), calls

    def test_seller_real_fields_only_and_json_roundtrip(self):
        data = fixture("seller")
        data["reviewsData"] = {"gig_url": "/someone/unrelated-review"}
        sdk, calls = self.sdk(html(data, SELLER))
        result = sdk.seller(SELLER)
        self.assertEqual(5, len(result.gigs))
        self.assertEqual([SELLER], calls)
        self.assertEqual("unknown", result.pagination)
        self.assertEqual([], result.to_dict()["followups"])
        self.assertEqual(result.to_dict(), json.loads(json.dumps(result.to_dict())))

    def test_seller_html_and_json_return_same_data_without_io(self):
        data = fixture("seller")
        with (
            patch.object(sqlite3, "connect", side_effect=AssertionError("DB forbidden")),
            patch.object(Path, "open", side_effect=AssertionError("File I/O forbidden")),
        ):
            self.assertEqual(parse_seller(data, SELLER), parse_seller(html(data), SELLER))

    def test_seller_missing_shape_is_not_empty_success(self):
        for data in ({}, {"seller": {"user": {"id": 1}}}, {"gigsData": []}):
            with self.subTest(data=data), self.assertRaises(ParseError):
                parse_seller(data, SELLER)

    def test_known_empty_seller_is_explicit_and_not_site_exhaustion(self):
        result = parse_seller({"seller": {"user": {"id": 1}}, "gigsData": []}, SELLER)
        self.assertEqual((), result.gigs)
        self.assertEqual("unknown", result.pagination)
        self.assertTrue(result.limitations)

    def test_seller_owner_mismatch_and_false_native_id_fail(self):
        for key, value in (("gig_url", "/another/persons-service"), ("gig_id", False)):
            data = fixture("seller")
            data["gigsData"][0][key] = value
            with self.subTest(key=key), self.assertRaises(ParseError):
                parse_seller(data, SELLER)

    def test_seller_declared_count_is_not_silently_ignored(self):
        data = fixture("seller")
        data["gigsData"] = data["gigsData"][:1]
        result = parse_seller(data, SELLER)
        self.assertTrue(any("approvedGigsCount" in item for item in result.limitations))

    def test_related_real_ids_remain_unresolved_and_do_not_trigger_fetches(self):
        data = fixture("related")
        sdk, calls = self.sdk(html(data, GIG))
        result = sdk.related(GIG)
        self.assertEqual([GIG], calls)
        self.assertEqual([str(x) for x in data["otherGigs"]["gigIds"]], [g.id for g in result.gigs])
        self.assertTrue(all(g.url is None for g in result.gigs))
        self.assertEqual([{"method": "seller", "url": SELLER}], result.to_dict()["followups"])

    def test_related_ignores_current_id_and_unrelated_json(self):
        data = fixture("related")
        own = data["overview"]["gig"]["id"]
        data["otherGigs"]["gigIds"] = [own]
        data["reviews"] = {"gig_id": 987654, "url": "/someone/not-a-related-gig"}
        result = parse_related(data, GIG)
        self.assertEqual((), result.gigs)
        self.assertEqual((), result.followups)

    def test_related_missing_or_changed_blocks_fail(self):
        base = fixture("related")
        for data in ({"overview": base["overview"]}, {**base, "otherGigs": []}):
            with self.subTest(data=data), self.assertRaises(ParseError):
                parse_related(data, GIG)

    def test_category_reuses_native_parser_with_real_projected_page(self):
        data = fixture("category")
        sdk, calls = self.sdk(html(data, CATEGORY.split("?", 1)[0]))
        result = sdk.category(CATEGORY)
        self.assertEqual([CATEGORY], calls)
        # The real page has 48 cards: gig 185359427 occurs twice.
        self.assertEqual(47, len(result.gigs))
        self.assertEqual(1, sum(g.id == "185359427" for g in result.gigs))
        self.assertEqual("more", result.pagination)
        self.assertEqual("category", result.followups[0].method)
        self.assertTrue(result.followups[0].url.endswith("page=2"))
        self.assertTrue(all(g.id and g.url for g in result.gigs))

    def test_category_does_not_drop_filter_query_when_following_pages(self):
        url = CATEGORY + "&budget=100"
        result = parse_listing(fixture("category"), url, source="category")
        self.assertIn("budget=100", result.followups[0].url)

    def test_search_has_same_contract_and_retains_query(self):
        sdk, calls = self.sdk(json.dumps(fixture("search")).encode())
        result = sdk.search(SEARCH)
        self.assertEqual([SEARCH], calls)
        self.assertEqual("search", result.source)
        # The real search has 48 cards: gig 429156139 occurs twice.
        self.assertEqual(47, len(result.gigs))
        self.assertEqual(1, sum(g.id == "429156139" for g in result.gigs))
        self.assertIn("query=wordpress", result.followups[0].url)
        self.assertIn("page=2", result.followups[0].url)

    def test_listing_json_and_html_share_interface(self):
        data = fixture("category")
        self.assertEqual(
            parse_listing(data, CATEGORY, source="category"),
            parse_listing(html(data), CATEGORY, source="category"),
        )

    def test_unknown_listing_shape_or_page_identity_fails(self):
        data = fixture("category")
        data["listingAttributes"]["page"] = 99
        for body in ({}, data):
            with self.subTest(body=body), self.assertRaises(ParseError):
                parse_listing(body, CATEGORY, source="category")

    def test_missing_listing_more_is_not_assumed_end(self):
        data = fixture("category")
        del data["rawListingData"]["has_more"]
        with self.assertRaises(ParseError):
            parse_listing(data, CATEGORY, source="category")

    def test_external_input_is_a_pure_import_not_a_search_engine(self):
        def forbidden(url):
            raise AssertionError("external import must not fetch")

        sdk = FiverrDiscovery(fetch=forbidden)
        result = sdk.external([GIG, GIG], source="provided-index-results")
        self.assertEqual(1, len(result.gigs))
        self.assertIsNone(result.gigs[0].id)
        self.assertEqual("provided-index-results", result.source_url)
        self.assertEqual("not_applicable", result.pagination)

    def test_external_native_zero_prefixed_id_is_not_rewritten(self):
        result = FiverrDiscovery(fetch=lambda _: None).external([{"url": GIG, "id": "001"}])
        self.assertEqual("001", result.gigs[0].id)

    def test_external_rejects_foreign_results_and_wrong_shapes(self):
        sdk = FiverrDiscovery(fetch=lambda _: None)
        for items in (["https://example.org/seller/service"], ["/categories/data"], [1], {}):
            with self.subTest(items=items), self.assertRaises(ParseError):
                sdk.external(items)

    def test_bad_source_url_is_rejected_before_fetch(self):
        sdk, calls = self.sdk(b"")
        for method, url in (
            (sdk.seller, "https://www.fiverr.com/categories"),
            (sdk.category, "https://www.fiverr.com/categories/data"),
            (sdk.related, "https://example.org/seller/service"),
            (sdk.search, "https://www.fiverr.com/seller/service"),
            (sdk.sitemap, "https://www.fiverr.com/sitemap_categories.xml.gz"),
        ):
            with self.subTest(url=url), self.assertRaises(ParseError):
                method(url)
        self.assertEqual([], calls)

    def test_http_failure_preserves_status_without_implicit_retry(self):
        sdk, calls = self.sdk(b"unavailable", status=403)
        with self.assertRaises(HTTPFailure) as caught:
            sdk.seller(SELLER)
        self.assertEqual(403, caught.exception.status_code)
        self.assertEqual(b"unavailable", caught.exception.body)
        self.assertEqual(1, len(calls))

    def test_gateway_failure_is_not_converted_or_replayed(self):
        error = GatewayError(503, "solver_local_state_or_result_unknown", retryable=False)
        calls = []

        def fetch(url):
            calls.append(url)
            raise error

        with self.assertRaises(GatewayError) as caught:
            FiverrDiscovery(fetch=fetch).seller(SELLER)
        self.assertIs(error, caught.exception)
        self.assertEqual(1, len(calls))

    def test_challenge_and_redirect_are_not_empty_success(self):
        sdk, _ = self.sdk(b'<title>Access denied</title><div id="px-captcha"></div>')
        with self.assertRaises(BlockedError):
            sdk.seller(SELLER)
        sdk, _ = self.sdk(b"body", effective="https://www.fiverr.com/someoneelse")
        with self.assertRaisesRegex(ParseError, "redirect_changed_resource"):
            sdk.seller(SELLER)

    def test_missing_or_oversized_gateway_body_fails(self):
        with self.assertRaisesRegex(ParseError, "missing_response_body"):
            FiverrDiscovery(fetch=lambda _: {"status": 200}).seller(SELLER)
        sdk = FiverrDiscovery(fetch=lambda _: {"status": 200, "text": "xxx"}, max_bytes=2)
        with self.assertRaisesRegex(ParseError, "response_too_large"):
            sdk.seller(SELLER)

    def test_gateway_redirect_cannot_change_listing_page_or_filters(self):
        requested = CATEGORY.replace("page=1", "page=2") + "&budget=100"
        sdk, calls = self.sdk(json.dumps(fixture("category")).encode(), effective=CATEGORY)
        with self.assertRaisesRegex(ParseError, "redirect_changed_query"):
            sdk.category(requested)
        self.assertEqual([requested], calls)

    def test_gateway_query_order_does_not_change_identity(self):
        sdk, _ = self.sdk(
            json.dumps(fixture("category")).encode(),
            effective=CATEGORY.split("?", 1)[0] + "?budget=100&page=1",
        )
        self.assertEqual(47, len(sdk.category(CATEGORY + "&budget=100").gigs))

    def test_gateway_redirect_cannot_reorder_repeated_values(self):
        # Known gap of the deferred prototype: sorting all pairs hid a swap of repeated values.
        requested = CATEGORY + "&tag=a&tag=b"
        sdk, _ = self.sdk(
            json.dumps(fixture("category")).encode(), effective=CATEGORY + "&tag=b&tag=a"
        )
        with self.assertRaisesRegex(ParseError, "redirect_changed_query"):
            sdk.category(requested)


if __name__ == "__main__":
    unittest.main()
