"""The page's server state (__NUXT_DATA__): decoded from its JSON reference format, never run."""

from datetime import datetime
import json

from collector.model import ParseError


def decode(text):
    try:
        pool = json.loads(text)
    except (ValueError, TypeError) as error:
        raise ParseError("upwork_nuxt_json_invalid") from error
    if not isinstance(pool, list) or not pool or len(pool) > 200000:
        raise ParseError("upwork_nuxt_pool_invalid")
    missing = object()
    cache: dict = {}
    active = set()

    def resolve(index, depth=0):
        if type(index) is not int or index < -1 or index >= len(pool) or depth > 256:
            raise ParseError("upwork_nuxt_reference_invalid")
        if index == -1:
            return missing
        if index in active:
            raise ParseError("upwork_nuxt_cycle_unsupported")
        if index in cache:
            return cache[index]
        active.add(index)
        value = pool[index]
        if isinstance(value, dict):
            fields = {}
            for key, reference in value.items():
                child = resolve(reference, depth + 1)
                if child is not missing:
                    fields[key] = child
            result: object = fields
        elif isinstance(value, list):
            if value and isinstance(value[0], str):
                if value[0] in ("Reactive", "ShallowReactive") and len(value) == 2:
                    result = resolve(value[1], depth + 1)
                elif value[0] == "UsnFacet" and len(value) == 2:
                    # Observed search-filter reducer. Preserve its tag and value;
                    # do not instantiate the site's JavaScript class.
                    result = {"$type": "UsnFacet", "value": resolve(value[1], depth + 1)}
                elif value[0] == "Set":
                    result = [resolve(reference, depth + 1) for reference in value[1:]]
                else:
                    raise ParseError("upwork_nuxt_tag_unsupported")
            else:
                result = [resolve(reference, depth + 1) for reference in value]
            if isinstance(result, list) and any(child is missing for child in result):
                raise ParseError("upwork_nuxt_undefined_array_unsupported")
        elif value is None or type(value) in (str, int, float, bool):
            result = value
        else:
            raise ParseError("upwork_nuxt_value_invalid")
        active.remove(index)
        cache[index] = result
        return result

    result = resolve(0)
    if not isinstance(result, dict):
        raise ParseError("upwork_nuxt_root_invalid")
    return result


def state(soup):
    """The decoded server state of a page, or None when the page has none."""
    script = soup.find("script", id="__NUXT_DATA__", type="application/json")
    return decode(script.get_text()) if script is not None else None


def timestamp(value):
    """A server time kept as the site wrote it, after checking it is an ISO time with a zone."""
    if value is None:
        return None
    try:
        valid = (
            isinstance(value, str) and datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo
        )
    except ValueError:
        valid = False
    if not valid:
        raise ParseError("upwork_server_timestamp_invalid")
    return value
