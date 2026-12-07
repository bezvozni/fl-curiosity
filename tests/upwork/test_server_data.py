"""Observed server contracts: stable identity, zero/null, taxonomy and native data."""

import json
from pathlib import Path
import tempfile
import unittest

from fl_curiosity.model import ParseError
from fl_curiosity.upwork import parser
from fl_curiosity.upwork.nuxt import decode
from fl_curiosity.tests.paths import STATE_TESTS


def nuxt(root):
    pool = []

    def put(value):
        index = len(pool)
        pool.append(None)
        if isinstance(value, dict):
            pool[index] = {k: put(v) for k, v in value.items()}
        elif isinstance(value, list):
            pool[index] = [put(v) for v in value]
        else:
            pool[index] = value
        return index

    put(root)
    return '<script id="__NUXT_DATA__" type="application/json">' + json.dumps(pool) + "</script>"


class ServerTests(unittest.TestCase):
    def test_native_detail_retains_client_competition_and_actual_publication(self):
        details = dict(
            job=dict(
                ciphertext="~01",
                publishTime="2026-11-23T14:29:24.067Z",
                clientActivity=dict(totalApplicants=0, totalHired=None),
            ),
            buyer=dict(isPaymentMethodVerified=False, stats=dict(hoursCount=0)),
            workHistory=[],
            applicants=None,
            auth=dict(secret="must not project"),
        )
        body = (
            '<script type="application/ld+json">'
            + json.dumps(dict(**{"@type": "JobPosting"}, title="Job", description="Description"))
            + "</script>"
        )
        body += nuxt(dict(vuex=dict(jobDetails=details, visitor=dict(ip="private"))))
        record = parser.parse(body.encode(), parser.BASE + "/jobs/~01", "detail").records[0]
        server = record.data["server_detail"]
        self.assertEqual(0, server["job"]["clientActivity"]["totalApplicants"])
        self.assertIsNone(server["job"]["clientActivity"]["totalHired"])
        self.assertFalse(server["buyer"]["isPaymentMethodVerified"])
        self.assertEqual([], server["workHistory"])
        self.assertIsNone(server["applicants"])
        self.assertNotIn("auth", server)
        self.assertNotIn("visitor", server)
        self.assertFalse(server["availability"]["applicant_identities_complete"])
        self.assertEqual(details["job"]["publishTime"], record.published_at)
        bad = body.replace('"~01"', '"~02"')
        with self.assertRaisesRegex(ParseError, "identity_mismatch"):
            parser.parse(bad.encode(), parser.BASE + "/jobs/~01", "detail")

    def test_search_checks_echo_paging_visible_identity_and_taxonomy(self):
        root = dict(
            vuex=dict(
                jobsSearch=dict(
                    jobs=[
                        dict(
                            ciphertext="~01",
                            title="Job",
                            description="Description",
                            publishedOn="2026-11-23T14:32:01Z",
                        )
                    ],
                    paging=dict(total=10000, offset=0, count=1),
                    jobsPerPage=10,
                    searchQueryCache=dict(sort="recency", page="1"),
                ),
                jobsFilters=dict(
                    filters=dict(
                        categories=[
                            dict(
                                value="123",
                                urlName="category2_uid",
                                label="Category",
                                subcategories=[dict(value="456", urlName="subcategory2_uid")],
                            )
                        ],
                        jobType=dict(name="t", options=[dict(value="0"), dict(value="1")]),
                    )
                ),
            )
        )
        body = '<main><article><a href="/jobs/~01">Job</a></article></main>' + nuxt(root)
        url = parser.BASE + "/nx/search/jobs/?sort=recency&page=1"
        page = parser.parse(body.encode(), url, "listing")
        info = page.records[0].data["search_page"]
        self.assertEqual(10000, info["paging"]["total"])
        self.assertEqual(["0", "1"], info["split_options"]["t"])
        self.assertEqual("456", info["categories"][0]["children"][0]["value"])
        with self.assertRaisesRegex(ParseError, "identity_mismatch"):
            parser.parse(body.encode(), url.replace("page=1", "page=2"), "listing")
        with self.assertRaisesRegex(ParseError, "visible_mismatch"):
            parser.parse(
                body.replace('href="/jobs/~01"', 'href="/jobs/~02"').encode(), url, "listing"
            )

    def test_page_past_the_reported_total_is_the_end_not_an_error(self):
        # Observed 07.12.2026: page=40 of a category whose total had shrunk to 36.
        def body(total, jobs=()):
            search = dict(
                jobs=list(jobs),
                paging=dict(total=total, offset=390, count=10),
                jobsPerPage=10,
                searchQueryCache=dict(sort="recency", category2_uid="7", page="40"),
            )
            return ("<main></main>" + nuxt(dict(vuex=dict(jobsSearch=search)))).encode()

        url = parser.BASE + "/nx/search/jobs/?sort=recency&category2_uid=7&page=40"
        page = parser.parse(body(36), url, "listing")
        self.assertEqual(([], []), (page.records, page.followups))
        # Inside the total an empty page is still a broken contract.
        with self.assertRaisesRegex(ParseError, "paging_invalid"):
            parser.parse(body(1000), url, "listing")

    def test_last_page_holds_only_what_is_left_of_the_total(self):
        # Observed 07.12.2026: page=6 of a subcategory with 54 jobs returns 4, count says 10.
        jobs = [
            dict(ciphertext=f"~0{i}", title="Job", description="D", publishedOn=None)
            for i in range(1, 5)
        ]
        search = dict(
            jobs=jobs,
            paging=dict(total=54, offset=50, count=10),
            jobsPerPage=10,
            searchQueryCache=dict(sort="recency", subcategory2_uid="9", page="6"),
        )
        body = "<main></main>" + nuxt(dict(vuex=dict(jobsSearch=search)))
        url = parser.BASE + "/nx/search/jobs/?sort=recency&subcategory2_uid=9&page=6"
        page = parser.parse(body.encode(), url, "listing")
        self.assertEqual(["~01", "~02", "~03", "~04"], [r.id for r in page.records])
        search["paging"]["total"] = 1000
        body = "<main></main>" + nuxt(dict(vuex=dict(jobsSearch=search)))
        with self.assertRaisesRegex(ParseError, "paging_invalid"):
            parser.parse(body.encode(), url, "listing")

    def test_a_card_that_only_moved_in_the_results_is_the_same_card(self):
        from fl_curiosity.upwork.kinds.search import card_data

        def card(position):
            return dict(
                search_page={"paging": {}},
                server_source=dict(ciphertext="~01", relevanceEncoded={"position": position}),
            )

        self.assertEqual(card_data(card(16)), card_data(card(29)))
        self.assertEqual({"server_source": {"ciphertext": "~01"}}, card_data(card(16)))

    def test_only_observed_facet_tag_is_preserved(self):
        self.assertEqual(
            {"facet": {"$type": "UsnFacet", "value": {"value": 0}}},
            decode('[{"facet":1},["UsnFacet",2],{"value":3},0]'),
        )
        with self.assertRaisesRegex(ParseError, "tag_unsupported"):
            decode('[{"facet":1},["UnknownFacet",2],{}]')
