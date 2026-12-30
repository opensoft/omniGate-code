"""Lose, repeat and delay each answer between the service, its parts and the machine."""

import pytest

from testkit.machine import Lost
from testkit.walk import check, walk

PUSH = {"push": True}
CALLS = {
    "approval": ("approval", "claim", "record"),
    "factory": ("profile", "worker", "sign_out", "confirm", "report_end"),
    "enrollment": ("lease", "binding", "genuine"),
    "evidence": ("machine",),
    "domain": ("check", "use"),
    "rings": ("machine", "ring", "release"),
    "launcher": ("describe", "launch", "observe"),
}
EACH = [(role, call) for role, calls in CALLS.items() for call in calls]
FROM_A_MACHINE = ("health", "next", "permit", "redeem", "started", "result", "ended")


def ends(w, repeated=False):
    path, _ = walk(w)
    check(w, repeated)
    assert w.status(path.job)["state"] == "verified" and w.observer.starts[path.job] == 1
    assert w.parts.approval.outcomes[path.job][:1] == ["verified"]
    return path


@pytest.mark.parametrize("fault", ["silent", "lost", "twice", "stranger"])
@pytest.mark.parametrize("role, call", EACH, ids=[f"{r}-{c}" for r, c in EACH])
def test_one_answer_of_a_part(world, role, call, fault):
    w = world(PUSH)
    part = w.parts.all[role]
    before = part.calls[call]
    part.fail(call, fault)
    ends(w, repeated=(call, fault) == ("launch", "twice"))
    if call != "use":
        assert part.calls[call] > before, "this call was never made"
        assert not part.faults[call], "the fault was never used"


@pytest.mark.parametrize("role, call", [("approval", "claim"), ("factory", "sign_out"), ("factory", "report_end"), ("approval", "record"), ("domain", "check")])
def test_several_lost_answers_in_a_row(world, role, call):
    """Each repeat is the same call with the same key, so it has one effect."""
    w = world(PUSH)
    part = w.parts.all[role]
    part.fail(call, "lost", "lost", "silent", "lost")
    ends(w)
    asked = [body for name, body in part.seen if name == call]
    assert len(asked) >= 4 and all(body == asked[0] for body in asked)


@pytest.mark.parametrize("role, call", [("approval", "approval"), ("factory", "sign_out"), ("enrollment", "genuine"), ("launcher", "launch"), ("domain", "check")])
def test_an_answer_that_comes_too_late(world, role, call):
    """The service has given up when the answer comes. The effect has happened all the same."""
    w = world(PUSH | {"limits": {"answer_milliseconds": 400}})
    w.parts.all[role].fail(call, 0.6)
    ends(w)


@pytest.mark.parametrize("times", [1, 3])
@pytest.mark.parametrize("operation", FROM_A_MACHINE)
def test_an_answer_to_a_machine_is_lost(world, operation, times):
    w = world({"machines": {"m1": {"kind": "linux", "slots": 1, "rings": ["alpha"], "copies": [("writer", 1)]}}})
    machine = w.machines["m1"]
    machine.lose = [operation] * times
    if operation == "health":
        for _ in range(times):
            with pytest.raises(Lost):
                machine.health()
    path = ends(w)
    assert not machine.lose and path


def test_everything_is_repeated(world):
    """Each part answers every call twice, and the machine sends everything twice."""
    w = world(PUSH)
    w.parts.launcher.times = 2
    for role, calls in CALLS.items():
        for call in calls:
            w.parts.all[role].always(call, "twice")
    for machine in w.machines.values():
        real = machine.call
        machine.call = lambda operation, body, lose=False, real=real: real(operation, body) and real(operation, body, lose)
    path = ends(w, repeated=True)
    assert len(w.attempts(path.job)) == 1
