"""A launcher only delivers. It gets each attempt once and decides nothing."""

import pytest

from omnigate.service import canonical

scenario = pytest.mark.scenario
PUSH = {"push": True}


@scenario("A launch request is sent")
def test_a_launch_request_carries_references_only(world):
    w = world(PUSH)
    job = w.job()
    (request,) = w.parts.launcher.requests
    assert request == {"job": job, "attempt": 1, "machine": "m1"}


def test_the_push_launcher_and_the_pull_give_the_same_result(world):
    for plan in (PUSH, {}):
        w = world(plan)
        job = w.job()
        w.holder(job).go()
        w.work(2)
        assert w.status(job)["state"] == "verified" and w.observer.starts[job] == 1


@scenario("A launcher delivers twice")
def test_a_second_delivery_starts_nothing(world):
    w = world(PUSH)
    w.parts.launcher.times = 3
    job = w.job()
    machine = w.holder(job)
    assert len(machine.launches) == 3
    entry = machine.go()
    for _ in range(2):
        # A machine that has forgotten everything takes the same launch as a new one.
        machine.journal.clear()
        again = machine.take()
        machine.redeem(again, machine.choose(again))
        assert not machine.start(again)
    assert w.observer.starts[job] == 1 and len(w.events("refused permit", job)) == 2
    assert entry["state"] == "ended"


@scenario("A launcher stays silent")
@pytest.mark.parametrize("fault", ["silent", "lost"])
def test_a_silent_launcher_is_not_asked_again(world, fault):
    w = world(PUSH)
    w.parts.launcher.always("launch", fault)
    job = w.job()
    w.parts.launcher.heal()
    w.work(4)
    assert w.parts.launcher.calls["launch"] == (1 if fault == "lost" else 0)
    assert len(w.events("launch", job)) == 1 and w.attempts(job)[0]["state"] == "open"
    if fault == "lost":
        w.holder(job).go()
        assert w.observer.starts[job] == 1
        return
    w.wait(601)
    assert w.attempts(job)[0]["closed"] == "never started"


@scenario("A launcher reports another machine or a finished job")
@pytest.mark.parametrize("report", [{"machine": "m2", "state": "delivered"}, {"machine": "m1", "state": "completed"}])
def test_a_report_of_a_launcher_changes_nothing(world, report):
    w = world(PUSH)
    w.parts.launcher.report = report
    job = w.job()
    before = w.attempts(job)
    w.work(3)
    assert w.attempts(job) == before and w.status(job)["state"] == "open"
    seen = [e["body"]["report"] for e in w.events("launcher report", job)]
    assert report in seen and seen.count(report) == 1


@scenario("The launcher does not fit its record")
@pytest.mark.parametrize("says", [
    {"available": False}, {"guarantees": []}, {"version": "2"}, {"digest": canonical.digest("other")}, {"name": "other"}, "silent",
])
def test_a_launcher_that_does_not_fit_its_record(world, says):
    w = world(PUSH)
    if says == "silent":
        w.parts.launcher.always("describe", "silent")
    else:
        w.parts.launcher.says |= says
    job = w.job()
    w.work(2)
    assert not w.parts.launcher.requests and w.attempts(job)[0]["launched"] is None
    assert not w.machines["m1"].next() and len(w.events("not launched", job)) == 1
    assert w.attempts(job)[0]["launcher"]["name"] == "test-push"


def test_the_pull_launcher_has_to_fit_its_record_too(world):
    w = world(start=False)
    launchers = {"linux": w.settings["launchers"]["linux"] | {"digest": canonical.digest("an older version")}}
    w.start(launchers=launchers)
    w.health()
    w.job()
    assert not w.machines["m1"].next()


def test_a_lost_answer_to_a_pull_is_not_handed_out_again(world):
    from testkit.machine import Lost

    w = world()
    job = w.job()
    machine = w.holder(job)
    machine.lose = ["next"]
    with pytest.raises(Lost):
        machine.next()
    assert machine.next() is None
    w.wait(601)
    assert w.attempts(job)[0]["closed"] == "never started"


def test_a_permit_is_given_to_its_own_machine_only(world):
    w = world()
    job = w.job()
    own = w.holder(job)
    other = next(m for m in w.machines.values() if m is not own)
    assert other.fetch(job, 1) is None and own.fetch(job, 1) and own.fetch(job, 2) is None


@pytest.mark.parametrize("then", ["out", "back"])
def test_a_machine_that_was_taken_out_gets_no_launch(world, then):
    w = world(PUSH)
    w.parts.launcher.says |= {"available": False}
    job = w.job()
    w.operator("out", machine="m1", why="a check")
    if then == "back":
        w.operator("back", machine="m1", nothing_runs=True, nothing_remains=True)
    w.parts.launcher.says |= {"available": True}
    w.work(2)
    assert not w.parts.launcher.requests and w.attempts(job)[0]["launched"] is None


def test_a_machine_that_is_out_of_service_gets_no_permit(world):
    w = world()
    job = w.job()
    machine = w.holder(job)
    w.operator("out", machine=machine.name, why="a check")
    assert machine.fetch(job, 1) is None
    w.operator("back", machine=machine.name, nothing_runs=True, nothing_remains=True)
    assert machine.next() is None, "its place was given away"
