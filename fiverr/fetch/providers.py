"""Recovered request interface, backed exclusively by the current VPN Hub."""

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextvars import copy_context
from threading import Event, Lock
from urllib.parse import quote

from ...network import get

PROVIDERS = ("hub",)
MAX_WORKERS = 256


def load_decodo():
    raise ValueError("legacy_provider_removed_use_hub")


def request_page(target, config, credential=None):
    if config.get("provider", "hub") != "hub":
        raise ValueError("legacy_provider_removed_use_hub")
    return get(
        target,
        domains=("www.fiverr.com", "fiverr.com"),
        provider=config.get("hub_provider", "auto"),
        timeout=min(config.get("timeout", 35), 70),
    )


def secret_values(credential):
    values = credential.values() if isinstance(credential, dict) else [credential]
    return [
        variant
        for value in values
        if isinstance(value, str) and value
        for variant in (value, quote(value, safe=""))
    ]


def bounded_map(function, values, *, workers):
    """Overlap blocking stages without submitting an entire large input at once."""
    if type(workers) is not int or not 1 <= workers <= MAX_WORKERS:
        raise ValueError("invalid_workers")
    source = iter(values)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="fiverr-io") as pool:
        pending = set()
        failed = Event()
        admission = Lock()

        def invoke(value):
            try:
                return function(value)
            except BaseException:
                with admission:
                    failed.set()
                raise

        def submit_one():
            with admission:
                if failed.is_set():
                    return False
                return reserve_one()

        def reserve_one():
            try:
                value = next(source)
            except StopIteration:
                return False
            pending.add(pool.submit(copy_context().run, invoke, value))
            return True

        try:
            for _ in range(workers):
                if not submit_one():
                    break
            while pending:
                completed, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in completed:
                    pending.remove(future)
                    yield future.result()
                    submit_one()
        finally:
            # A stopped consumer still joins submitted HTTP owners before returning.
            for future in pending:
                future.cancel()
