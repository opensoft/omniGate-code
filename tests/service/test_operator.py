"""What an operator sees and does, and what a freeze stops."""

import pytest

from testkit.steps import running, signed_out
from testkit.world import executor

scenario = pytest.mark.scenario


@scenario("A freeze during live work")
def test_a_freeze_stops_launches_and_nothing_else(world):
    w = world()
    job, machine, entry = running(w)
    assert w.operator("freeze")[0] == 200
    other = w.request()
    assert w.submit(other)[0] == 200
    w.work(3)
    assert not w.attempts(other["envelope"]["job_id"])
    assert machine.health()["attempts"][0]["do"] == "go on"
    machine.work(entry)
    assert machine.report_result(entry)["result"] == "waiting"
    machine.report_end(entry)
    w.work(2)
    assert w.status(job)["state"] == "verified"
    assert w.stop(other["envelope"]["job_id"])[1]["state"] == "stopped"
    w.restart()
    third = w.job()
    assert not w.attempts(third), "a restart does not end the freeze"
    w.operator("unfreeze")
    w.work()
    assert w.attempts(third)


def test_an_attempt_that_was_placed_is_not_launched_in_a_freeze(world):
    w = world({"push": True})
    w.parts.launcher.says |= {"available": False}
    job = w.job()
    w.operator("freeze")
    w.parts.launcher.says |= {"available": True}
    w.work(2)
    assert not w.parts.launcher.requests
    w.operator("unfreeze")
    w.work()
    assert len(w.parts.launcher.requests) == 1 and job


@scenario("A permit was launched before the freeze")
def test_no_first_redemption_in_a_freeze(world):
    w = world()
    job, machine, entry = signed_out(w)
    w.operator("freeze")
    assert "inputs" not in machine.redeem(entry) and not machine.start(entry)
    w.wait(601)
    assert w.attempts(job)[0]["closed"] == "never started" and not w.observer.starts


def test_the_operator_sees_everything_that_the_requirement_names(world):
    w = world()
    w.parts.evidence.machines["m2"]["update_waits_since"] = "2025-12-01T00:00:00Z"
    job, machine, entry = signed_out(w)
    waiting = w.job(facts={})
    second = w.job()
    other = machine.take()
    machine.redeem(other, machine.choose(other, executor=executor("x")))
    seen = w.operator("look")[1]
    why = {(row["job"], row["machine"]): row["why_not"] for row in seen["eligible"]}
    assert "a security update has waited too long" in why[second, "m2"]
    assert [c["copy"] for m in seen["machines"] for c in m["copies"]] == [1, 2, 3, 4]
    assert "not listed" in seen["refused_choices"][0]["reason"]
    assert seen["launchers"]["linux"]["name"] == "host-pull"
    assert {a["job"] for a in seen["attempts"]} == {job, second}
    assert seen["waiting"][0]["job"] == waiting and seen["run"]["frozen"] is False and entry


def test_no_operator_operation_approves_a_job_or_issues_a_permit(world):
    from omnigate.service.api import WAYS

    assert set(WAYS["operator"]) == {"look", "freeze", "unfreeze", "restored", "confirm", "allow", "out", "back"}
    w = world()
    made = w.request()
    assert w.submit(made, approve=False)[0] == 422
    for operation in ("look", "freeze", "unfreeze"):
        w.operator(operation)
    w.work()
    assert not w.rows("SELECT * FROM permits") and not w.rows("SELECT * FROM approvals")


def test_a_machine_that_is_not_out_cannot_be_put_back(world):
    w = world()
    assert w.operator("back", machine="m1", nothing_runs=True, nothing_remains=True)[0] == 422
    assert w.operator("out", machine="m9", why="x")[0] == 422
