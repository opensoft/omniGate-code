"""One way to read JSON and one way to write it, so that a digest always means the same."""

import json
from hashlib import sha256


class Malformed(ValueError):
    """Not JSON, or JSON that two readers could understand differently."""


def _once(pairs):
    found = dict(pairs)
    if len(found) != len(pairs):
        raise Malformed("a name stands twice in one object")
    return found


def _no(name):
    raise Malformed(f"{name} is not a number")


def read(raw):
    try:
        return json.loads(raw, object_pairs_hook=_once, parse_constant=_no)
    except (ValueError, RecursionError) as fault:
        raise Malformed(str(fault)) from fault


def write(item):
    return json.dumps(item, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(item):
    """Of bytes or text as they are, and of anything else as canonical JSON."""
    raw = item if isinstance(item, bytes) else item.encode() if isinstance(item, str) else write(item)
    return "sha256:" + sha256(raw).hexdigest()
