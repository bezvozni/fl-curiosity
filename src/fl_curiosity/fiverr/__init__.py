"""Public Fiverr API, backed by the single parser module."""

from importlib import import_module

__all__ = ("NAME", "DOMAINS", "BASE", "start_url", "parse")


def __getattr__(name):
    if name not in __all__:
        raise AttributeError(name)
    value = getattr(import_module(".parser", __name__), name)
    globals()[name] = value
    return value
