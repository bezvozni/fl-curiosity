"""Evidence and completeness checks for embedded Fiverr seller portfolios."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from bs4 import BeautifulSoup

from fl_curiosity.model import ParseError
from fl_curiosity.store import Store
from fl_curiosity.fiverr.parsing.portfolio import (
    parse_api,
    portfolio_media,
    portfolio_requests,
    portfolio_summary,
)
from fl_curiosity.fiverr.parsing.page import _references, extract_json
from fl_curiosity.tests.paths import FIVERR_FIXTURES, STATE_TESTS

CDN = "https://fiverr-res.cloudinary.com/image/upload/project.png"
API = "https://www.fiverr.com/portfolio/api/sellers/editor/portfolio"


def project(identifier="one", total=1):
    return {
        "id": identifier,
        "title": "A project",
        "source": "EXTERNAL",
        "description": None,
        "price": {"amount": "0"},
        "projectStartedAt": 0,
        "items": {
            "nodes": [
                {
                    "id": "attachment-one",
                    "attachment": {
                        "contentType": "video/mp4",
                        "previewUrl": CDN,
                        "mediaUrl": CDN + "?media",
                        "pdfOpenUrl": None,
                        "metadata": {"width": 0},
                    },
                }
            ],
            "totalCount": total,
        },
    }


class PortfolioTests(unittest.TestCase):
    def test_project_variants_share_identity_and_keep_exact_native_provenance(self):
        payload = {
            "portfolio": {
                "projectsCount": 1,
                "portfolioProjects": [{"id": "one", "title": "Work", "item": CDN}],
            },
            "seller": {
                "portfolios": {
                    "totalCount": 1,
                    "portfolioProjects": [
                        {"id": "one", "title": "Work", "item": CDN + "?variant=2", "totalCount": 4}
                    ],
                }
            },
        }
        before = deepcopy(payload)
        media = portfolio_media(payload, _references)
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0]["identity_path"], "seller_portfolio.id:one")
        self.assertEqual(
            [ref["source_path"] for ref in media[0]["references"]],
            ["portfolio.portfolioProjects[0].item", "seller.portfolios.portfolioProjects[0].item"],
        )
        self.assertEqual(len(media[0]["source"]["appearances"]), 2)
        self.assertEqual(media[0]["source"]["appearances"][1]["project"]["totalCount"], 4)
        self.assertEqual(payload, before)
        self.assertTrue(portfolio_summary(payload)["projects_complete"])
        self.assertFalse(portfolio_summary(payload)["complete"])

    def test_duplicate_titles_do_not_merge_different_projects(self):
        payload = {
            "portfolio": {
                "portfolioProjects": [
                    {"id": "one", "title": "Work", "item": CDN},
                    {"id": "two", "title": "Work", "item": CDN},
                ]
            }
        }
        media = portfolio_media(payload, _references)
        self.assertEqual(len(media), 2)
        self.assertNotEqual(media[0]["identity_path"], media[1]["identity_path"])

    def test_missing_project_ids_remain_distinct_and_null_items_preserve_projects(self):
        payload = {"portfolio": {"portfolioProjects": [{"item": None}, {"item": None}]}}
        media = portfolio_media(payload, _references)
        self.assertEqual(len(media), 2)
        self.assertEqual([item["references"] for item in media], [[], []])
        self.assertNotEqual(media[0]["identity_path"], media[1]["identity_path"])

    def test_absence_null_and_known_zero_have_different_completeness(self):
        for payload in ({}, {"portfolio": None, "seller": None}):
            with self.subTest(payload=payload):
                summary = portfolio_summary(payload)
                self.assertIsNone(summary["projects_count"])
                self.assertFalse(summary["complete"])
                self.assertEqual(portfolio_media(payload, _references), [])
        zero = portfolio_summary({"portfolio": {"projectsCount": 0}})
        self.assertEqual(zero["projects_count"], 0)
        self.assertTrue(zero["complete"])
        self.assertTrue(zero["projects_complete"])

    def test_next_ids_and_conflicting_counts_never_indicate_complete_enumeration(self):
        payload = {
            "portfolio": {"projectsCount": 0, "nextProjectIds": ["next"]},
            "seller": {"portfolios": {"totalCount": 1}},
        }
        summary = portfolio_summary(payload)
        self.assertEqual(summary["projects_count"], 0)
        self.assertTrue(summary["count_conflict"])
        self.assertEqual(summary["next_project_ids"], ["next"])
        self.assertFalse(summary["projects_complete"])

    def test_unattributed_thumbnails_intro_and_avatar_keep_separate_scopes(self):
        payload = {
            "portfolio": {"portfolioProjectsThumbs": [{"photo_url": CDN}]},
            "seller": {
                "introVideo": {"url": CDN + "?video"},
                "user": {"profileImage": {"previewUrl": {"url": CDN + "?avatar"}}},
            },
        }
        media = portfolio_media(payload, _references)
        self.assertEqual(
            [item["scope"] for item in media],
            ["seller_portfolio_preview", "seller_intro_video", "seller_avatar"],
        )
        self.assertEqual(
            [item["references"][0]["url"] for item in media],
            [CDN, CDN + "?video", CDN + "?avatar"],
        )

    def test_url_validation_and_placeholder_flag_use_the_existing_parser(self):
        payload = {"portfolio": {"portfolioProjects": [{"id": "p", "item": "not a URL"}]}}
        with self.assertRaisesRegex(ValueError, "invalid_media_url"):
            portfolio_media(payload, _references)
        payload["portfolio"]["portfolioProjects"][0]["item"] = CDN + "?PLACEHOLDER"
        self.assertTrue(
            portfolio_media(payload, _references)[0]["references"][0]["requires_resolution"]
        )

    def test_malformed_supported_structures_fail_without_silent_data_loss(self):
        cases = [
            {"portfolio": 0},
            {"portfolio": {"projectsCount": False}},
            {"portfolio": {"projectsCount": -1}},
            {"portfolio": {"portfolioProjects": {}}},
            {"portfolio": {"portfolioProjects": [None]}},
            {"portfolio": {"portfolioProjects": [{"id": False}]}},
            {"portfolio": {"portfolioProjects": [{"item": 0}]}},
            {"portfolio": {"nextProjectIds": [0]}},
            {"portfolio": {"portfolioProjectsThumbs": [False]}},
            {"seller": {"introVideo": {"url": False}}},
            {"seller": {"user": {"profileImage": {"previewUrl": "bad"}}}},
        ]
        for payload in cases:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                portfolio_media(payload, _references)

    def test_real_saved_html_keeps_project_previews_and_reports_missing_projects(self):
        root = FIVERR_FIXTURES / "gig-audits" / "20261001T091125Z-video-editor"
        payload = extract_json(
            (root / "response.sanitized.html").read_text(encoding="utf-8"),
            "https://www.fiverr.com/user173/do-professional-video-editing-or-whatever-you-want",
        )
        summary = portfolio_summary(payload)
        self.assertEqual(summary["projects_count"], 14)
        self.assertEqual(summary["observed_projects"], 5)
        self.assertEqual(len(summary["next_project_ids"]), 9)
        self.assertFalse(summary["complete"])
        projects = [
            item
            for item in portfolio_media(payload, _references)
            if item["scope"] == "seller_portfolio"
        ]
        self.assertEqual(len(projects), 5)
        self.assertTrue(all(item["references"] for item in projects))
        self.assertTrue(all(len(item["source"]["appearances"]) == 2 for item in projects))


class PortfolioAPITests(unittest.TestCase):
    def parse(self, source, url=API):
        return parse_api(json.dumps(source).encode(), url, _references)

    def test_index_keeps_first_project_and_requests_other_fresh_native_ids(self):
        first = project()
        second = project("two")
        source = {"projects": [first, second], "firstProject": first, "totalProjects": 2}
        before = deepcopy(source)
        page = self.parse(source)
        self.assertEqual([r.kind for r in page.records], ["seller_portfolio", "portfolio_project"])
        self.assertEqual([r.id for r in page.records], ["editor", "editor:one"])
        self.assertEqual([r.url for r in page.followups], [API + "/two"])
        self.assertEqual([r.kind for r in page.followups], ["detail"])
        self.assertTrue(page.records[0].data["all_projects"])
        self.assertFalse(page.records[0].data["content_complete"])
        full = page.records[1]
        self.assertEqual(full.url, API + "/one")
        self.assertEqual(full.data["username"], "editor")
        self.assertEqual(full.data["capture_source_path"], "firstProject")
        self.assertEqual(full.data["source"], first)
        self.assertEqual(source, before)

    def test_project_preserves_null_zero_media_roles_and_project_local_paths(self):
        source = project()
        page = self.parse(source, API + "/one")
        record = page.records[0]
        self.assertEqual(record.description, "")
        self.assertIsNone(record.data["source"]["description"])
        self.assertEqual(record.data["source"]["projectStartedAt"], 0)
        self.assertEqual(
            record.data["source"]["items"]["nodes"][0]["attachment"]["metadata"]["width"], 0
        )
        self.assertTrue(record.data["content_complete"])
        self.assertEqual(
            [r["source_path"] for r in record.data["media_references"]],
            ["items.nodes[0].attachment.previewUrl", "items.nodes[0].attachment.mediaUrl"],
        )
        self.assertEqual({r["item_index"] for r in record.data["media_references"]}, {0})
        self.assertEqual(
            {r["item_id"] for r in record.data["media_references"]}, {"attachment-one"}
        )
        self.assertEqual(page.followups, [])

    def test_truncated_indexes_and_project_nodes_are_explicitly_incomplete(self):
        first = project(total=2)
        page = self.parse({"projects": [first], "firstProject": first, "totalProjects": 3})
        self.assertFalse(page.complete)
        self.assertFalse(page.records[0].data["all_projects"])
        self.assertFalse(page.records[1].data["content_complete"])
        detail = self.parse(first, API + "/one")
        self.assertFalse(detail.complete)
        self.assertEqual(detail.records[0].data["items_total"], 2)
        self.assertEqual(detail.records[0].data["items_observed"], 1)

    def test_partial_embedded_first_project_still_schedules_its_full_api_response(self):
        first = project(total=2)
        source = {"projects": [first, project("two")], "firstProject": first, "totalProjects": 2}
        before = deepcopy(source)
        page = self.parse(source)
        self.assertEqual([request.url for request in page.followups], [API + "/one", API + "/two"])
        self.assertTrue(page.records[0].data["all_projects"])
        self.assertFalse(page.records[1].data["content_complete"])
        self.assertEqual(page.records[1].data["source"], first)
        self.assertEqual(source, before)

    def test_empty_index_and_empty_project_are_known_empty_not_missing(self):
        index = self.parse({"projects": [], "firstProject": None, "totalProjects": 0})
        self.assertTrue(index.complete)
        self.assertTrue(index.records[0].data["all_projects"])
        self.assertEqual(index.followups, [])
        empty = project(total=0)
        empty["items"]["nodes"] = []
        record = self.parse(empty, API + "/one").records[0]
        self.assertTrue(record.data["content_complete"])
        self.assertEqual(record.data["media_references"], [])

    def test_internal_project_can_have_an_observed_null_title(self):
        internal = project()
        internal.update(title=None, source="INTERNAL")
        page = self.parse({"projects": [internal], "firstProject": internal, "totalProjects": 1})
        self.assertEqual(page.records[1].title, "Portfolio project one")
        self.assertIsNone(page.records[1].data["source"]["title"])
        self.assertTrue(page.records[0].data["all_projects"])

    def test_missing_native_display_titles_can_be_saved_without_rewriting_the_source(self):
        root = STATE_TESTS
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as directory:
            store = Store(Path(directory) / "portfolio.sqlite")
            try:
                for index, title in enumerate((None, "", "   ")):
                    source = project("item-" + str(index))
                    source["title"] = title
                    url = API + "/" + source["id"]
                    page = self.parse(source, url)
                    run = store.start("fiverr", url, kind="detail")
                    task = store.claim(run, "portfolio-test")
                    store.finish(task, page, json.dumps(source).encode())
                    saved = store.db.execute(
                        "SELECT title,data_json FROM records WHERE record_id=?",
                        ("editor:" + source["id"],),
                    ).fetchone()
                    self.assertEqual(saved["title"], "Portfolio project " + source["id"])
                    self.assertEqual(
                        json.loads(saved["data_json"])["data"]["source"]["title"], title
                    )
            finally:
                store.close()

    def test_missing_full_first_project_requests_each_observed_project(self):
        page = self.parse({"projects": [project()], "firstProject": None, "totalProjects": 1})
        self.assertEqual([r.url for r in page.followups], [API + "/one"])
        self.assertEqual(len(page.records), 1)

    def test_project_identity_must_match_the_requested_path(self):
        with self.assertRaisesRegex(ParseError, "identity_mismatch"):
            self.parse(project("other"), API + "/one")
        with self.assertRaisesRegex(ParseError, "identity_mismatch"):
            self.parse(
                {"projects": [project()], "firstProject": project("other"), "totalProjects": 1}
            )

    def test_route_validation_does_not_accept_other_hosts_mutations_or_query_paths(self):
        for url in (
            API.replace("https://", "http://"),
            API.replace("www.fiverr.com", "www.fiverr.com.evil.example"),
            API.replace("www.fiverr.com", "user@www.fiverr.com"),
            API + "?page=2",
            API + "#fragment",
            API + "/one/edit",
            API + "/%2Fother",
            API.replace("/editor/", "/../"),
        ):
            with self.subTest(url=url), self.assertRaises(ParseError):
                self.parse(project(), url)

    def test_bad_json_missing_counts_and_malformed_nodes_fail(self):
        with self.assertRaisesRegex(ParseError, "json_invalid"):
            parse_api(b'{"projects":', API, _references)
        bad = [
            {"projects": [], "firstProject": None},
            {"projects": [], "firstProject": None, "totalProjects": False},
            {"projects": [project()], "firstProject": None, "totalProjects": 0},
            {"projects": [project(), project()], "firstProject": None, "totalProjects": 2},
        ]
        for source in bad:
            with self.subTest(source=source), self.assertRaises(ParseError):
                self.parse(source)
        for items in ({}, {"nodes": None, "totalCount": 0}, {"nodes": [], "totalCount": False}):
            source = project()
            source["items"] = items
            with self.subTest(items=items), self.assertRaises(ParseError):
                self.parse(source, API + "/one")

    def test_requests_use_only_observed_index_route_and_username(self):
        soup = BeautifulSoup(
            '<script id="layout-routes" type="application/json">'
            + json.dumps(
                {
                    "portfolio_page_seller_portfolio_data": "/portfolio/api/sellers/:username/portfolio"
                }
            )
            + "</script>",
            "html.parser",
        )
        payload = {
            "portfolio": {"username": "editor", "nextProjectIds": ["stale-id"]},
            "seller": {"user": {"name": "editor"}},
        }
        requests = portfolio_requests(payload, soup)
        self.assertEqual([request.url for request in requests], [API])
        self.assertEqual([request.kind for request in requests], ["detail"])
        self.assertEqual(portfolio_requests(payload, BeautifulSoup("", "html.parser")), [])
        self.assertEqual(portfolio_requests(payload, None), [])
        self.assertEqual(portfolio_requests({}, soup), [])
        payload["seller"]["user"]["name"] = "other"
        with self.assertRaisesRegex(ParseError, "identity_mismatch"):
            portfolio_requests(payload, soup)

    def test_requests_reject_changed_native_routes_and_unsafe_usernames(self):
        for template in (
            "https://evil.example/:username",
            "/users/:username/portfolio/new",
            "/portfolio/api/sellers/:username/portfolio/:project_id",
        ):
            soup = BeautifulSoup(
                '<script id="layout-routes">'
                + json.dumps({"portfolio_page_seller_portfolio_data": template})
                + "</script>",
                "html.parser",
            )
            with self.subTest(template=template), self.assertRaises(ParseError):
                portfolio_requests({"portfolio": {"username": "editor"}}, soup)
        soup = BeautifulSoup(
            '<script id="layout-routes">'
            + json.dumps(
                {
                    "portfolio_page_seller_portfolio_data": "/portfolio/api/sellers/:username/portfolio"
                }
            )
            + "</script>",
            "html.parser",
        )
        with self.assertRaises(ParseError):
            portfolio_requests({"portfolio": {"username": "editor/other"}}, soup)


if __name__ == "__main__":
    unittest.main()
