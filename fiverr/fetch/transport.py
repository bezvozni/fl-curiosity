"""Hub transports of the Fiverr collector: pages (with the CAPTCHA ledger) and CDN files."""

from ...transport import HubTransport
from ... import captcha_ledger
from ..urls import DOMAINS

MEDIA_HOSTS = ("fiverr-res.cloudinary.com",)
MEDIA_MAX_BYTES = 256 * 1024 * 1024
BINARY_MEDIA_TYPES = ("image/", "video/", "audio/", "application/pdf", "application/octet-stream")


class PageTransport(HubTransport):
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


def binary_media(headers):
    """True for a declared binary media body; HTML pages keep their challenge check."""
    for name, value in (headers or {}).items():
        if isinstance(name, str) and name.lower() == "content-type" and isinstance(value, str):
            return value.split(";")[0].strip().lower().startswith(BINARY_MEDIA_TYPES)
    return False


class MediaTransport(HubTransport):
    """Hub transport for Fiverr CDN files.

    The shared challenge check feeds the body to an HTML parser; binary video bytes can
    contain "<![" and make that parser raise. A binary media answer is not a challenge page;
    text answers are still checked as before.
    """

    @staticmethod
    def _protection(body, headers, *, url=None, status=200):
        if status in (200, 206) and binary_media(headers):
            return None
        return HubTransport._protection(body, headers, url=url, status=status)

    @staticmethod
    def _challenge(body, headers, *, url=None, status=200):
        return MediaTransport._protection(body, headers, url=url, status=status) == "challenge"


def page_transport(*, solve_challenges=False, ledger=None):
    """`ledger` is the collector folder that keeps captcha-solves.json."""
    return PageTransport(DOMAINS, solve_challenges=solve_challenges, ledger=ledger)


def media_transport():
    transport = MediaTransport(
        MEDIA_HOSTS, site="fiverr", use_session=True, max_body_bytes=MEDIA_MAX_BYTES
    )
    transport.maintenance_wait_seconds = 0
    return transport
