"""CAPTCHA-only Hub selection and lease rejection without external traffic."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import io
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from ..gateway import (
    RouteClient as VPNHubClient,
    RouteMaintenanceTimeout as VPNHubMaintenanceTimeout,
)

from ..transport import HTTPFailure, HubMaintenance, HubTransport
from .captcha_routes import CaptchaOnlyHubClient


def provider(name="checked", address="192.0.2.1", **changes):
    row = {
        "id": name,
        "healthy": True,
        "available": True,
        "active_leases": 0,
        "exit_ip": address,
        "page_checks": {"fiverr": {"captcha": True, "exit_ip": address}},
    }
    row.update(changes)
    return row


def route(name="checked", address="192.0.2.1"):
    return {
        "lease_id": "known-lease",
        "provider": name,
        "session_report": {"exit_ip": address},
        "expires_at": time.time() + 900,
        "local_proxy_url": "http://unused.invalid:1",
    }


class CaptchaRoutesTests(unittest.TestCase):
    def setUp(self):
        CaptchaOnlyHubClient._selection_cursor = 0
        self.client = CaptchaOnlyHubClient()

    def acquire(self, before=None, after=None, result=None):
        before = {"providers": [provider()]} if before is None else before
        after = deepcopy(before) if after is None else after
        result = route() if result is None else result
        with (
            patch.object(self.client, "status", side_effect=[before, after]),
            patch.object(VPNHubClient, "acquire", return_value=result) as acquire,
            patch.object(self.client, "release", return_value={"released": True}) as release,
        ):
            value = self.client.acquire(
                external=True, allowed_domains=("fiverr.com",), request_id="original"
            )
        return value, acquire, release

    def test_checked_current_ip_uses_fixed_provider_and_preserves_request_options(self):
        result, acquire, release = self.acquire()
        self.assertEqual(result["lease_id"], "known-lease")
        self.assertEqual(acquire.call_args.kwargs["provider"], "checked")
        self.assertEqual(acquire.call_args.kwargs["request_id"], "original")
        self.assertTrue(acquire.call_args.kwargs["external"])
        self.assertEqual(acquire.call_args.kwargs["allowed_domains"], ("fiverr.com",))
        release.assert_not_called()

    def test_refreshed_status_allows_own_lease_reservation(self):
        after = {"providers": [provider(available=False, active_leases=1)]}
        result, acquire, release = self.acquire(after=after)
        self.assertEqual(result["lease_id"], "known-lease")
        release.assert_not_called()

    def test_only_literal_captcha_true_on_current_ip_is_eligible(self):
        # Without result=page none of these rows is a clean fallback either.
        for change in (
            {"captcha": False},
            {"captcha": None},
            {"captcha": 1},
            {"exit_ip": "192.0.2.2"},
            {"ip_changed": True},
            {"ip_changed": None},
        ):
            with self.subTest(change=change):
                row = provider()
                row["page_checks"]["fiverr"].update(change)
                with (
                    patch.object(self.client, "status", return_value={"providers": [row]}),
                    patch.object(VPNHubClient, "acquire") as acquire,
                ):
                    with self.assertRaises(VPNHubMaintenanceTimeout):
                        self.client.acquire()
                    acquire.assert_not_called()

    def test_unhealthy_unavailable_and_shared_busy_ip_are_not_selected(self):
        rows = [
            provider("unhealthy", healthy=False),
            provider("unavailable", available=False),
            provider("candidate"),
            provider("busy-same-ip", active_leases=1),
        ]
        with (
            patch.object(self.client, "status", return_value={"providers": rows}),
            patch.object(VPNHubClient, "acquire") as acquire,
        ):
            with self.assertRaises(VPNHubMaintenanceTimeout):
                self.client.acquire()
            acquire.assert_not_called()

    def test_current_ip_captcha_count_survives_a_later_clear_check(self):
        row = provider()
        row["page_checks"]["fiverr"].update(captcha=False, captcha_count=3)
        result, acquire, release = self.acquire(
            before={"providers": [row]}, after={"providers": [row]}
        )
        self.assertEqual(result["lease_id"], "known-lease")
        self.assertEqual(acquire.call_args.kwargs["provider"], "checked")
        release.assert_not_called()

    def test_captcha_history_still_requires_exact_current_ip_and_valid_counter(self):
        for change in (
            {"captcha_count": 0},
            {"captcha_count": -1},
            {"captcha_count": True},
            {"captcha_count": "3"},
            {"captcha_count": None},
            {"exit_ip": "192.0.2.2"},
            {"ip_changed": True},
        ):
            with self.subTest(change=change):
                row = provider()
                row["page_checks"]["fiverr"].update(captcha=False, captcha_count=3)
                row["page_checks"]["fiverr"].update(change)
                self.assertIsNone(self.client._checked_ip(row))

    def test_disappearing_captcha_evidence_releases_the_original_lease(self):
        before = provider()
        before["page_checks"]["fiverr"].update(captcha=False, captcha_count=3)
        after = deepcopy(before)
        after["page_checks"]["fiverr"]["captcha_count"] = 0
        with (
            patch.object(
                self.client, "status", side_effect=[{"providers": [before]}, {"providers": [after]}]
            ),
            patch.object(VPNHubClient, "acquire", return_value=route()) as acquire,
            patch.object(self.client, "release", return_value={"released": True}) as release,
        ):
            with self.assertRaises(VPNHubMaintenanceTimeout):
                self.client.acquire()
            acquire.assert_called_once()
            release.assert_called_once_with("known-lease")

    def test_status_outage_or_invalid_shape_defers_before_acquisition(self):
        for result in (TimeoutError(), None, {"providers": None}):
            with self.subTest(result=type(result).__name__):
                status_options = (
                    {"side_effect": result}
                    if isinstance(result, Exception)
                    else {"return_value": result}
                )
                with (
                    patch.object(self.client, "status", **status_options),
                    patch.object(VPNHubClient, "acquire") as acquire,
                ):
                    with self.assertRaises(VPNHubMaintenanceTimeout):
                        self.client.acquire()
                    acquire.assert_not_called()

    def test_captcha_routes_are_preferred_over_clean_pages(self):
        clean = provider("clean", "192.0.2.9")
        clean["page_checks"]["fiverr"].update(captcha=False, captcha_count=0, result="page")
        rows = [clean, provider("checked")]
        with patch("sys.stderr"):
            selected = self.client._select({"providers": rows}, "auto")
        self.assertEqual(selected, ("checked", "192.0.2.1"))
        decision = CaptchaOnlyHubClient.last_decision
        self.assertEqual(decision["route_set"], "captcha")
        self.assertEqual((decision["captcha_candidates"], decision["clean_candidates"]), (1, 1))

    def test_clean_pages_on_current_ip_are_the_fallback(self):
        clean = provider("clean", "192.0.2.9")
        clean["page_checks"]["fiverr"].update(captcha=False, captcha_count=0, result="page")
        rejected = []
        for name, change in (
            ("mixed", {"result": "mixed"}),
            ("error", {"result": "error", "captcha": None}),
            ("stale", {"exit_ip": "192.0.2.99"}),
            ("changed", {"ip_changed": True}),
            ("counter", {"captcha_count": None}),
        ):
            row = deepcopy(clean)
            row["id"] = name
            row["exit_ip"] = f"198.51.100.{len(rejected) + 1}"
            row["page_checks"]["fiverr"]["exit_ip"] = row["exit_ip"]
            row["page_checks"]["fiverr"].update(change)
            rejected.append(row)
        with patch("sys.stderr"):
            selected = self.client._select({"providers": [*rejected, clean]}, "auto")
        self.assertEqual(selected, ("clean", "192.0.2.9"))
        self.assertEqual(CaptchaOnlyHubClient.last_decision["route_set"], "clean_fallback")

    def test_clean_fallback_lease_is_accepted_after_acquisition(self):
        clean = provider()
        clean["page_checks"]["fiverr"].update(captcha=False, captcha_count=0, result="page")
        with patch("sys.stderr"):
            result, acquire, release = self.acquire(before={"providers": [clean]})
        self.assertEqual(result["lease_id"], "known-lease")
        self.assertEqual(acquire.call_args.kwargs["provider"], "checked")
        release.assert_not_called()

    def test_no_captcha_and_no_clean_route_defers_with_reason(self):
        row = provider()
        row["page_checks"]["fiverr"].update(captcha=False, captcha_count=0, result="error")
        with (
            patch("sys.stderr"),
            patch.object(self.client, "status", return_value={"providers": [row]}),
            patch("fl_parsing.transport.requests.Session") as session,
        ):
            with HubTransport(("fiverr.com",), hub=self.client) as transport:
                with self.assertRaises(HubMaintenance) as raised:
                    transport.get("https://fiverr.com/categories")
            session.assert_not_called()
        self.assertEqual(raised.exception.reason, "hub_maintenance")
        self.assertEqual(raised.exception.detail, "fiverr_routes_unavailable")
        self.assertIsNone(CaptchaOnlyHubClient.last_decision["route_set"])

    def test_concurrent_selections_are_distributed_without_auto_fallback(self):
        rows = [provider(str(i), f"192.0.2.{i + 1}") for i in range(8)]
        with ThreadPoolExecutor(max_workers=8) as executor:
            selected = list(
                executor.map(lambda _: self.client._select({"providers": rows}, "auto"), range(8))
            )
        self.assertEqual({name for name, address in selected}, {str(i) for i in range(8)})

    def test_explicit_provider_never_falls_back_to_another(self):
        with self.assertRaises(VPNHubMaintenanceTimeout):
            self.client._select({"providers": [provider()]}, "missing")

    def test_changed_provider_session_ip_or_current_checker_releases_exact_lease(self):
        for mutation in ("provider", "route_ip", "current_ip", "captcha", "ip_changed"):
            with self.subTest(mutation=mutation):
                result = route()
                current = provider()
                if mutation == "provider":
                    result["provider"] = "unexpected"
                elif mutation == "route_ip":
                    result["session_report"]["exit_ip"] = "192.0.2.2"
                elif mutation == "current_ip":
                    current = provider(address="192.0.2.2")
                else:
                    current["page_checks"]["fiverr"][mutation] = (
                        False if mutation == "captcha" else True
                    )
                with (
                    patch.object(
                        self.client,
                        "status",
                        side_effect=[{"providers": [provider()]}, {"providers": [current]}],
                    ),
                    patch.object(VPNHubClient, "acquire", return_value=result),
                    patch.object(
                        self.client, "release", return_value={"released": True}
                    ) as release,
                ):
                    with self.assertRaises(VPNHubMaintenanceTimeout):
                        self.client.acquire()
                    release.assert_called_once_with("known-lease")

    def test_post_acquire_status_outage_requires_acknowledged_release(self):
        with (
            patch.object(
                self.client, "status", side_effect=[{"providers": [provider()]}, TimeoutError()]
            ),
            patch.object(VPNHubClient, "acquire", return_value=route()),
            patch.object(self.client, "release", return_value={"released": False}) as release,
        ):
            with self.assertRaises(VPNHubMaintenanceTimeout):
                self.client.acquire()
            release.assert_called_once_with("known-lease")

    def test_unknown_acquisition_and_known_api_errors_are_preserved(self):
        errors = [
            TimeoutError("acquisition unknown"),
            HTTPError("http://hub.invalid", 409, "busy", {}, io.BytesIO(b"{}")),
            HTTPError("http://hub.invalid", 410, "expired", {}, io.BytesIO(b"{}")),
        ]
        for error in errors:
            with self.subTest(error=type(error).__name__):
                with (
                    patch.object(self.client, "status", return_value={"providers": [provider()]}),
                    patch.object(VPNHubClient, "acquire", side_effect=error),
                    patch.object(self.client, "release") as release,
                ):
                    with self.assertRaises(type(error)) as raised:
                        self.client.acquire()
                    self.assertIs(raised.exception, error)
                    release.assert_not_called()

    def test_transport_defers_before_target_http_when_no_eligible_ip(self):
        with (
            patch.object(self.client, "status", return_value={"providers": []}),
            patch("fl_parsing.transport.requests.Session") as session,
        ):
            with HubTransport(("fiverr.com",), hub=self.client) as transport:
                with self.assertRaises(HubMaintenance):
                    transport.get("https://fiverr.com/categories")
            session.assert_not_called()

    def test_transport_defers_after_rejected_lease_without_target_http(self):
        with (
            patch.object(self.client, "status", return_value={"providers": [provider()]}),
            patch.object(VPNHubClient, "acquire", return_value=route("wrong")),
            patch.object(self.client, "release", return_value={"released": True}) as release,
            patch("fl_parsing.transport.requests.Session") as session,
        ):
            with HubTransport(("fiverr.com",), hub=self.client) as transport:
                with self.assertRaises(HubMaintenance):
                    transport.get("https://fiverr.com/categories")
            release.assert_called_once_with("known-lease")
            session.assert_not_called()

    def test_unacknowledged_rejection_blocks_transport_before_target_http(self):
        for release_result in (TimeoutError(), {}, None):
            with self.subTest(release_result=type(release_result).__name__):
                release_options = (
                    {"side_effect": release_result}
                    if isinstance(release_result, Exception)
                    else {"return_value": release_result}
                )
                with (
                    patch.object(self.client, "status", return_value={"providers": [provider()]}),
                    patch.object(VPNHubClient, "acquire", return_value=route("wrong")),
                    patch.object(self.client, "release", **release_options) as release,
                    patch("fl_parsing.transport.requests.Session") as session,
                ):
                    with HubTransport(("fiverr.com",), hub=self.client) as transport:
                        with self.assertRaises(HTTPFailure) as raised:
                            transport.get("https://fiverr.com/categories")
                        self.assertTrue(raised.exception.blocked)
                        self.assertTrue(raised.exception.permanent)
                    release.assert_called_once_with("known-lease")
                    session.assert_not_called()


if __name__ == "__main__":
    unittest.main()
