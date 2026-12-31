"""The provisional formats: marked as such, strict, and clear about what does not fit."""

import json
from importlib.resources import files

import pytest

from omnigate.service import formats
from testkit.steps import released

scenario = pytest.mark.scenario
NAMES = [
    "answers", "caller", "command", "decision", "host", "host-answers", "host-call", "machine", "operator", "permit",
    "request", "settings", "worker-record",
]
UNKNOWN = "provisional.omnigate.request.9"


def test_every_format_is_known_here():
    folder = files("omnigate.service.formats")
    assert sorted(f.name[:-5] for f in folder.iterdir() if f.name.endswith(".json")) == NAMES


@pytest.mark.parametrize("name", NAMES)
def test_every_format_is_marked_as_provisional(name):
    schema = formats.schema(name).schema
    assert schema["$id"] == f"urn:omnigate:provisional:{name}"
    assert schema["description"].startswith("PROVISIONAL.")


@pytest.mark.parametrize("name", NAMES)
def test_no_format_lets_an_unknown_name_in(name):
    """Every object that a format describes is closed, or says why more may stand there."""
    def look(part, path):
        if isinstance(part, dict):
            if part.get("type") == "object" and "properties" in part and "additionalProperties" not in part:
                open_ones.append(path)
            for key, value in part.items():
                look(value, f"{path}.{key}")
        elif isinstance(part, list):
            for n, value in enumerate(part):
                look(value, f"{path}.{n}")

    open_ones = []
    look(formats.schema(name).schema, name)
    if name == "answers":       # another part may say more than this version reads
        open_ones = []
    # The existing envelope of openXfactory is taken as it is.
    assert set(open_ones) <= {"request.properties.envelope.properties.issuer_principal_ref"}, open_ones


@pytest.mark.parametrize("answer, usable", [
    ({"approval": None}, True), ({}, False), ({"reason": "no approval for this job"}, False),
    ({"approval": None, "current": True}, False), ({"approval": ""}, False), ({"approval": "a-1"}, False),
], ids=str)
def test_only_one_answer_says_that_a_job_has_no_approval(answer, usable):
    assert (formats.problem("answers", {"approval.approval": answer}) is None) == usable


def test_an_unknown_version_is_named(world):
    w = world()
    made = w.request()
    status, said = w.submit(made | {"version": UNKNOWN})
    assert (status, said["class"], said.get("unsupported")) == (422, "refused", ["version=" + UNKNOWN])


@pytest.mark.parametrize("path, value, field", [
    (["record", "version"], UNKNOWN, f"record.version={UNKNOWN}"), (["record", "class"], "urgent", "record.class=urgent"),
    (["record", "gpu"], 1, "record.gpu"), (["priority"], 1, "priority"), (["record", "order", "shell"], "x", "record.order.shell"),
    (["envelope", "schema_version"], 7, "envelope.schema_version=7"),
])
def test_an_unknown_need_is_named(world, path, value, field):
    w = world()
    made = json.loads(json.dumps(w.request()))
    part = made
    for step in path[:-1]:
        part = part[step]
    part[path[-1]] = value
    status, said = w.submit(made)
    assert status == 422 and said.get("unsupported") == [field], said


@pytest.mark.parametrize("path", [["record"], ["record", "skill"], ["envelope", "job_id"], ["envelope"]], ids=".".join)
def test_a_missing_name_is_named(world, path):
    w = world()
    made = w.request()
    w.approve(made)
    part = made
    for step in path[:-1]:
        part = part[step]
    del part[path[-1]]
    status, said = w.submit(made, approve=False)
    assert status == 422 and said.get("field") == ".".join(path), said


def test_the_set_up_file_of_the_made_up_machine_has_its_format(world):
    w = world()
    for machine in w.machines.values():
        made = machine.setup | {"service": machine.setup["service"] | {"url": "http://127.0.0.1:1"}}
        assert formats.problem("machine", made) is None
        assert formats.problem("machine", made | {"service": {"url": "http://127.0.0.1:1"}}) == ("service.key", "this is missing")
        assert formats.problem("machine", made | {"enrollment": "x"}) == ("enrollment", "this name is not known")


@scenario("An answer changes its form")
@pytest.mark.parametrize("operation, change", [
    ("health", {"more": 1}), ("health", {"time": "now"}), ("next", {"launch": 1}), ("redeem", {"source": None}),
    ("redeem", {"do": "wait"}), ("permit", {"permit": {}}),
])
def test_an_answer_in_another_form_is_noticed(world, operation, change):
    """The test kit compares every answer to a machine with its published format, in every test."""
    w = world()
    said = {}
    for machine in w.machines.values():
        def send(asked, body, real=machine.send):
            status, found = real(asked, body)
            said.setdefault(asked, found)
            if status == 200 and found.get("do", "start") == "start":
                said[asked] = found
            return status, found
        machine.send = send
    released(w)
    w.health()
    assert w.fitting(operation, 200, said[operation])
    with pytest.raises(AssertionError, match="does not have its format"):
        w.fitting(operation, 200, said[operation] | change)
