"""Prefer current Hub exits where its Fiverr checker found a CAPTCHA.

When no such exit exists, fall back to current exits whose Fiverr check returned
a clean page. Selection never sends a target request. Hub still owns route
reservations and the normal transport owns HTTP, cookies, the lease and solver
lifecycle.
"""

import json
import sys
import threading
import time

from ..gateway import RouteMaintenanceTimeout as VPNHubMaintenanceTimeout


class VPNHubClient:
    """Historical base stub for legacy Fiverr route-selection unit tests."""

    def status(self):
        raise NotImplementedError("Direct VPN Hub calls are retired; use Request Gateway 18890")

    def acquire(self, **options):
        raise NotImplementedError("Direct VPN Hub calls are retired; use Request Gateway 18890")

    def release(self, lease_id):
        raise NotImplementedError("Direct VPN Hub calls are retired; use Request Gateway 18890")


class CaptchaOnlyHubClient(VPNHubClient):
    """Require a matching current checker report before handing out a lease."""

    _selection_lock = threading.Lock()
    _selection_cursor = 0
    # The latest selection outcome, shared by all clients of this process.
    last_decision = None

    @staticmethod
    def _current_report(provider):
        """Return the exit and its Fiverr report only when both describe the current IP."""
        if not isinstance(provider, dict) or provider.get("healthy") is not True:
            return None, None
        address = provider.get("exit_ip")
        reports = provider.get("page_checks")
        report = reports.get("fiverr") if isinstance(reports, dict) else None
        if (
            not isinstance(address, str)
            or not address
            or not isinstance(report, dict)
            or report.get("exit_ip") != address
            or report.get("ip_changed", False) is not False
        ):
            return None, None
        return address, report

    @staticmethod
    def _checked_ip(provider):
        """Current exit where the Fiverr checker observed a CAPTCHA."""
        address, report = CaptchaOnlyHubClient._current_report(provider)
        if address is None or not (
            report.get("captcha") is True
            or (type(report.get("captcha_count")) is int and report["captcha_count"] > 0)
        ):
            return None
        return address

    @staticmethod
    def _clean_ip(provider):
        """Current exit where the Fiverr checker received a page without any CAPTCHA."""
        address, report = CaptchaOnlyHubClient._current_report(provider)
        if (
            address is None
            or report.get("result") != "page"
            or report.get("captcha") is not False
            or type(report.get("captcha_count")) is not int
            or report["captcha_count"] != 0
        ):
            return None
        return address

    @classmethod
    def _eligible_ip(cls, provider):
        """Either route set; a route chosen from one set may move to the other meanwhile."""
        return cls._checked_ip(provider) or cls._clean_ip(provider)

    @classmethod
    def _record_decision(cls, route_set, provider, captcha_count, clean_count):
        decision = {
            "event": "fiverr_route_selection",
            "at": time.time(),
            "route_set": route_set,
            "provider": provider,
            "captcha_candidates": captcha_count,
            "clean_candidates": clean_count,
        }
        cls.last_decision = decision
        try:
            # One line per decision in the worker's stderr log; never fails selection.
            print(json.dumps(decision, ensure_ascii=False), file=sys.stderr, flush=True)
        except Exception:
            pass

    @staticmethod
    def _providers(status):
        if not isinstance(status, dict) or not isinstance(status.get("providers"), list):
            raise ValueError("invalid_hub_provider_status")
        return [row for row in status["providers"] if isinstance(row, dict)]

    def _select(self, status, requested):
        providers = self._providers(status)
        busy_ips = {
            row.get("exit_ip")
            for row in providers
            if isinstance(row.get("active_leases"), int) and row["active_leases"] > 0
        }
        selectable = [
            row
            for row in providers
            if isinstance(row.get("id"), str)
            and row["id"]
            and (requested == "auto" or row["id"] == requested)
            and row.get("available") is True
            and row.get("auto_select", True) is not False
            and row.get("exit_ip") not in busy_ips
        ]
        captcha = [row for row in selectable if self._checked_ip(row) is not None]
        clean = [row for row in selectable if self._clean_ip(row) is not None]
        # CAPTCHA routes stay preferred; clean pages are used only when none exist.
        route_set, candidates = ("captcha", captcha) if captcha else ("clean_fallback", clean)
        if not candidates:
            self._record_decision(None, None, 0, 0)
            raise VPNHubMaintenanceTimeout("fiverr_routes_unavailable")
        candidates.sort(key=lambda row: row["id"])
        with CaptchaOnlyHubClient._selection_lock:
            chosen = candidates[CaptchaOnlyHubClient._selection_cursor % len(candidates)]
            CaptchaOnlyHubClient._selection_cursor += 1
        self._record_decision(route_set, chosen["id"], len(captcha), len(clean))
        return chosen["id"], chosen["exit_ip"]

    def _reject(self, route):
        """Only acknowledged deletion permits the outer queue to defer safely."""
        lease_id = route.get("lease_id") if isinstance(route, dict) else None
        if not isinstance(lease_id, str) or not lease_id:
            raise RuntimeError("fiverr_captcha_route_outcome_unknown")
        result = self.release(lease_id)
        if not isinstance(result, dict) or type(result.get("released")) is not bool:
            raise RuntimeError("fiverr_captcha_route_release_outcome_unknown")
        raise VPNHubMaintenanceTimeout("fiverr_captcha_route_changed")

    def acquire(
        self,
        provider="auto",
        ttl_seconds=900,
        external=False,
        allowed_domains=(),
        wait_seconds=60,
        maintenance_wait_seconds=600,
        *,
        request_id=None,
        recovery_wait_seconds=600,
    ):
        # A status failure before acquisition cannot have created a lease. Do not
        # poll here: the queue owns interruptible retry/backoff and STOP handling.
        try:
            selected, address = self._select(self.status(), provider)
        except VPNHubMaintenanceTimeout:
            raise
        except Exception:
            raise VPNHubMaintenanceTimeout("fiverr_checker_status_unavailable") from None
        route = super().acquire(
            provider=selected,
            ttl_seconds=ttl_seconds,
            external=external,
            allowed_domains=allowed_domains,
            wait_seconds=wait_seconds,
            maintenance_wait_seconds=maintenance_wait_seconds,
            request_id=request_id,
            recovery_wait_seconds=recovery_wait_seconds,
        )
        # A fixed provider can change its exit during acquisition. Re-read the
        # checker instead of trusting either its old report or the provider name.
        try:
            current = next(
                (row for row in self._providers(self.status()) if row.get("id") == selected),
                None,
            )
            report = route.get("session_report") if isinstance(route, dict) else None
            accepted = (
                isinstance(route, dict)
                and route.get("provider") == selected
                and isinstance(report, dict)
                and report.get("exit_ip") == address
                and self._eligible_ip(current) == address
            )
        except Exception:
            accepted = False
        if not accepted:
            self._reject(route)
        return route
