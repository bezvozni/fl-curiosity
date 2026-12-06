"""Fiverr catalogue transport, media leases and retry policy; no database access."""

import threading

from requests import Response

from ...transport import HTTPFailure, HubTransport
from ... import captcha_ledger
from .. import parser
from .media import ALLOWED_HOSTS

TRANSIENT_NETWORK_ERRORS = frozenset(
    {
        "TimeoutError",
        "Timeout",
        "ConnectTimeout",
        "ReadTimeout",
        "ConnectionError",
        "ConnectionResetError",
        "ConnectionAbortedError",
        "RequestException",
        "BrokenPipeError",
        "RemoteDisconnected",
        "IncompleteRead",
        "ChunkedEncodingError",
        "DNSError",
        "ProxyError",
        "Request exceeded total time limit",
        "Response exceeded total time limit",
        "incomplete_body",
        # A media lease of unknown outcome: no CAPTCHA, just another try later (ADR-0007).
        "hub_acquisition_unknown",
    }
)


def transient_network_error(error, status=None):
    """Recognize completed target GET failures without guessing solver/acquire outcomes."""
    if not isinstance(error, str):
        return False
    if error in TRANSIENT_NETWORK_ERRORS:
        return True
    for prefix in ("HTTP ", "http_"):
        if error.startswith(prefix) and len(error) == len(prefix) + 3:
            number = error[len(prefix) :]
            if number.isascii() and number.isdigit():
                return int(number) in (408, 429) or 500 <= int(number) <= 599
    return (
        error == "HTTPFailure"
        and type(status) is int
        and (status in (408, 429) or 500 <= status <= 599)
    )


def retry_delay(attempts):
    return min(300, 2 ** min(9, max(0, attempts - 1)))


def media_retry_delay(failures):
    """Short retries first; a file that keeps failing is retried hours apart, never dropped."""
    if failures <= 3:
        return retry_delay(failures)
    return min(6 * 3600, 300 * 2 ** min(10, failures - 3))


class CatalogueTransport(HubTransport):
    """Hub transport that counts paid CAPTCHA solves in the collector folder."""

    def __init__(self, *args, ledger=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.ledger = ledger

    def get(self, url, *, headers=None):
        before = self.solves
        try:
            return super().get(url, headers=headers)
        finally:
            if self.ledger is not None and self.solves > before:
                captcha_ledger.record(self.ledger, self.solves - before)


def catalogue_transport(*, solve_challenges=False, ledger=None):
    """`ledger` is the collector folder that keeps captcha-solves.json."""
    return CatalogueTransport(parser.DOMAINS, solve_challenges=solve_challenges, ledger=ledger)


BINARY_MEDIA_TYPES = ("image/", "video/", "audio/", "application/pdf", "application/octet-stream")


def binary_media(headers):
    """True for a declared binary media body; HTML pages keep their challenge check."""
    for name, value in (headers or {}).items():
        if isinstance(name, str) and name.lower() == "content-type" and isinstance(value, str):
            return value.split(";")[0].strip().lower().startswith(BINARY_MEDIA_TYPES)
    return False


class MediaTransport(HubTransport):
    """Hub transport for Fiverr CDN files.

    The shared challenge check feeds the body to an HTML parser. Binary video
    bytes can contain "<![" and make that parser raise AssertionError after the
    whole body was already received. A successful binary media response is
    not an HTML challenge page; text responses are still checked as before.
    """

    @staticmethod
    def _protection(body, headers, *, url=None, status=200):
        if status in (200, 206) and binary_media(headers):
            return None
        return HubTransport._protection(body, headers, url=url, status=status)

    @staticmethod
    def _challenge(body, headers, *, url=None, status=200):
        return MediaTransport._protection(body, headers, url=url, status=status) == "challenge"


class MediaLeases:
    """Reuse one Hub lease per media thread within one download batch.

    A fresh lease for every file spent most of the media time on acquire and
    release. Each thread owns its transport; a failed or refused response
    drops that lease so the next file starts on a newly selected route.
    """

    def __init__(self, max_bytes):
        self.max_bytes = min(max_bytes, 256 * 1024 * 1024)
        self.local = threading.local()
        self.lock = threading.Lock()
        self.transports = []

    def _transport(self):
        transport = getattr(self.local, "transport", None)
        if transport is None:
            transport = MediaTransport(
                tuple(ALLOWED_HOSTS),
                site="fiverr",
                use_session=True,
                max_body_bytes=self.max_bytes,
            )
            transport.maintenance_wait_seconds = 0
            self.local.transport = transport
            with self.lock:
                self.transports.append(transport)
        return transport

    def _drop(self, transport):
        self.local.transport = None
        with self.lock:
            if transport in self.transports:
                self.transports.remove(transport)
        transport.close()

    def get(self, url, **options):
        transport = self._transport()
        failure = None
        try:
            body, status, effective = transport.get(url, headers=options.get("headers"))
        except HTTPFailure as error:
            self._drop(transport)
            if error.body is None:
                raise
            body, status, effective = error.body, error.status_code, url
            failure = {
                "type": "HTTPFailure",
                "status_code": status,
                "blocked": error.blocked,
                "permanent": error.permanent,
            }
        except BaseException:
            self._drop(transport)
            raise
        headers = dict(transport.last_headers)
        if failure is None and status in (401, 403, 429):
            self._drop(transport)
        response = Response()
        response._content = body
        response._content_consumed = True
        response.status_code = status
        response.url = effective
        response.encoding = "utf-8"
        response.headers.update(headers)
        response.parser_failure = failure
        return response

    def close(self):
        with self.lock:
            transports, self.transports = self.transports, []
        for transport in transports:
            try:
                transport.close()
            except Exception:
                pass
