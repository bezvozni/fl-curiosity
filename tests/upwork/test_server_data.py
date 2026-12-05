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

    def test_only_observed_facet_tag_is_preserved(self):
        self.assertEqual(
            {"facet": {"$type": "UsnFacet", "value": {"value": 0}}},
            decode('[{"facet":1},["UsnFacet",2],{"value":3},0]'),
        )
        with self.assertRaisesRegex(ParseError, "tag_unsupported"):
            decode('[{"facet":1},["UnknownFacet",2],{}]')

    def test_offline_refresh_keeps_sources_times_and_observation_identity(self):
        from fl_curiosity.model import Page
        from fl_curiosity.store import Store
        from fl_curiosity.upwork.http import refresh_saved_details

        body = (
            '<script type="application/ld+json">'
            + json.dumps({"@type": "JobPosting", "title": "Job", "description": "Description"})
            + "</script>"
        )
        body += nuxt(
            dict(
                vuex=dict(
                    jobDetails=dict(
                        job=dict(ciphertext="~01", publishTime="2026-11-23T14:29:24Z"),
                        buyer=dict(stats=dict(hoursCount=0)),
                    )
                )
            )
        )
        body = body.encode()
        url = parser.BASE + "/jobs/~01"
        root = STATE_TESTS
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root) as folder:
            store = Store(Path(folder) / "orders.sqlite")
            try:
                run = store.start("upwork", url, kind="detail", scope="detail")
                task = store.claim(run, "offline")
                old = parser.parse(body, url, "detail").records[0]
                old.data.pop("server_detail")
                old.published_at = None
                store.finish(task, Page([old], []), body)
                before = tuple(
                    store.db.execute("SELECT fetched_at,sha256,body FROM responses").fetchone()
                )
                times = tuple(
                    store.db.execute("SELECT first_seen_at,last_seen_at FROM records").fetchone()
                )
                self.assertEqual(1, refresh_saved_details(store)["refreshed_observations"])
                self.assertEqual(0, refresh_saved_details(store)["refreshed_observations"])
                self.assertEqual(
                    before,
                    tuple(
                        store.db.execute("SELECT fetched_at,sha256,body FROM responses").fetchone()
                    ),
                )
                self.assertEqual(
                    times,
                    tuple(
                        store.db.execute(
                            "SELECT first_seen_at,last_seen_at FROM records"
                        ).fetchone()
                    ),
                )
                self.assertIn(
                    "server_detail",
                    json.loads(store.db.execute("SELECT data_json FROM records").fetchone()[0])[
                        "data"
                    ],
                )
                self.assertEqual(
                    1, store.db.execute("SELECT count(*) FROM observations").fetchone()[0]
                )
            finally:
                store.close()
