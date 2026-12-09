"""Times of the result databases: ISO 8601 UTC text."""

from datetime import datetime, timezone
import time


def utc(moment=None):
    return datetime.fromtimestamp(time.time() if moment is None else moment, timezone.utc)
