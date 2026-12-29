# Adapted for omniGate-code. See provenance.json.
from omnigate.rings.corpus import collect
from omnigate.rings.reader import run


def test_reference_answers():
    for data, expected in collect():
        assert run(data) == dict(expected, kind="report"), (
            data["case"],
            data["variant"],
        )
