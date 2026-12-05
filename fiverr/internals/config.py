"""Validate file and CLI configurations before any paid network request."""

import re

from ..fetch.providers import MAX_WORKERS


def positive(value, name, maximum=None):
    if type(value) is not int or value < 1 or (maximum is not None and value > maximum):
        raise ValueError("invalid_" + name)


def transport(config):
    if config.get("provider") not in ("hub", "scraperapi", "decodo"):
        raise ValueError("invalid_provider")
    positive(config.get("timeout"), "timeout", 900)
    if not isinstance(config.get("country"), str) or not re.fullmatch(
        "[A-Za-z]{2}", config["country"]
    ):
        raise ValueError("invalid_country")
    if type(config.get("session_number")) is not int or not 0 <= config["session_number"] < 2**31:
        raise ValueError("invalid_session_number")
    if type(config.get("raw_only", False)) is not bool:
        raise ValueError("invalid_raw_only")


def search(config):
    transport(config)
    if not isinstance(config.get("query"), str) or not config["query"].strip():
        raise ValueError("missing_query")
    for field, maximum in (("workers", MAX_WORKERS), ("attempts", 5), ("safety_pages", 1000)):
        positive(config.get(field), field, maximum)
    if config.get("max_pages") is not None:
        positive(config["max_pages"], "max_pages")
    if config.get("field_profile") != "minimal-v1" or config.get("raw_only"):
        raise ValueError("unsupported_search_profile")
    if config.get("schema_version") != 1:
        raise ValueError("unsupported_search_config")


def pipeline(config):
    if not isinstance(config.get("query"), str) or not config["query"].strip():
        raise ValueError("missing_query")
    positive(config.get("max_gigs"), "max_gigs")
    search(
        {
            **config,
            "provider": config["search_provider"],
            "attempts": 1,
            "field_profile": "minimal-v1",
            "raw_only": False,
        }
    )
    transport({**config, "provider": config["detail_provider"]})
