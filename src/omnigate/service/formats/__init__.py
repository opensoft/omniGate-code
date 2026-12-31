"""Provisional formats, until openXfactory publishes the shared ones.

Each is taken from the draft source rules at the revisions that the ratified change
records. Nothing outside omniGate may rely on them.
"""

import re
from datetime import datetime
from functools import lru_cache
from importlib.resources import files

from jsonschema import Draft202012Validator, FormatChecker, ValidationError, validators
from referencing import Registry
from referencing.jsonschema import DRAFT202012

from .. import canonical


DATES = FormatChecker(formats=())


@DATES.checks("date-time", raises=ValueError)
def there_is(moment):
    """A pattern lets February 30 through. The pattern beside it says how the text looks."""
    return not isinstance(moment, str) or bool(datetime.fromisoformat(moment))


def whole(validator, pattern, item, schema):
    """A pattern is about the whole text. Python's own `$` would let a line end after it through."""
    if validator.is_type(item, "string") and not re.fullmatch(pattern, item):
        yield ValidationError(f"{item!r} does not match {pattern!r}")


Format = validators.extend(Draft202012Validator, {"pattern": whole})


def load(name):
    return canonical.read(files(__package__).joinpath(name + ".json").read_bytes())


def named(uri):
    """One format may name another one, such as the permit inside an answer.

    Its `$schema` is left out, because the library would then go on there with its own rules.
    """
    found = load(uri.rpartition(":")[2])
    return DRAFT202012.create_resource({name: rule for name, rule in found.items() if name != "$schema"})


@lru_cache(maxsize=None)
def schema(name):
    found = load(name)
    Format.check_schema(found)
    return Format(found, registry=Registry(retrieve=named), format_checker=DATES)


def problem(name, item):
    """The first thing that does not fit, as a path and a reason. None when all fits."""
    for fault in sorted(schema(name).iter_errors(item), key=lambda f: (len(f.absolute_path), str(list(f.absolute_path)))):
        path = [str(step) for step in fault.absolute_path]
        if fault.validator == "additionalProperties" and isinstance(fault.instance, dict):
            unknown = sorted(set(fault.instance) - set(fault.schema.get("properties", {})))
            return ".".join([*path, unknown[0]]), "this name is not known"
        if fault.validator == "required":
            lacking = sorted(set(fault.validator_value) - set(fault.instance))
            return ".".join([*path, lacking[0]]), "this is missing"
        return ".".join(path) or name, "this has the wrong form"
    return None
