"""A machine can return a permit unused, and the job does not go back and forth."""

import pytest

from testkit.steps import placed, released, signed_out

scenario = pytest.mark.scenario
ONE = {"machines": {"m1": {"kind": "linux", "slots": 2, "rings": ["alpha"], "copies": [("writer", 1)]}}}


def machines_of(w, job):
    return [a["machine"] for a in w.attempts(job)]


@scenario("No worker on the machine fits")
@pytest.mark.parametrize("point", [placed, signed_out])
def test_a_returned_permit(world, point):
    w = world()
    job, machine, entry = point(w)
    assert machine.give_back(entry)[0] == 200
    assert w.attempts(job)[0]["closed"] == "never started" and len(w.events("place released", job)) == 1
    w.work(2)
    assert machines_of(w, job) == ["m1", "m2"]
    if point is signed_out:
        assert w.parts.factory.signed_in[job, 1] == 1


@scenario("A job does not go back and forth")
def test_a_job_that_every_machine_returned_waits(world):
    w = world()
    job, machine, entry = placed(w)
    machine.give_back(entry)
    w.work()
    m2 = w.machines["m2"]
    m2.give_back(m2.take())
    for _ in range(3):
        w.health()
        w.work()
    assert machines_of(w, job) == ["m1", "m2"] and w.status(job)["state"] == "waits"
    look = w.operator("look")[1]
    assert "came back" in look["waiting"][0]["why"] and len(look["returned"]) == 2


def test_a_changed_report_lets_the_job_come_again(world):
    w = world(ONE)
    job, machine, entry = placed(w)
    machine.give_back(entry)
    w.work(2)
    assert machines_of(w, job) == ["m1"]
    w.parts.enrollment.bindings["writer", 2] = {"machine": "m1", "revision": 1, "current": True}
    machine.copies.append({"worker": "writer", "version": "1", "copy": 2, "profile": "text-worker"})
    machine.health()
    w.work()
    assert machines_of(w, job) == ["m1", "m1"]


@scenario("A return comes after the input")
def test_a_return_after_the_input(world):
    w = world()
    job, machine, entry = released(w)
    status, said = machine.give_back(entry, proof=machine.never())
    assert status == 422 and said["class"] == "refused"
    assert w.attempts(job)[0]["state"] == "open" and len(w.places()) == 1


def test_a_return_without_proof_is_refused(world):
    w = world()
    job, machine, entry = placed(w)
    assert machine.give_back(entry, proof=machine.never() | {"journal_closed": False})[0] == 422
    assert w.attempts(job)[0]["state"] == "open"


def test_a_return_by_another_machine_is_refused(world):
    w = world()
    job, machine, entry = placed(w)
    other = next(m for m in w.machines.values() if m is not machine)
    assert other.give_back(entry, proof=other.never())[0] == 403
    assert w.attempts(job)[0]["state"] == "open"


@scenario("A returned job is placed again")
def test_a_job_comes_again_when_the_copy_is_free(world):
    w = world(ONE)
    first, machine, entry = signed_out(w)
    machine.copies.append({"worker": "ghost", "version": "1", "copy": 1, "profile": "text-worker"})
    machine.health()
    second, _, other = placed(w)
    machine.give_back(other, "its only fitting copy is in use")
    w.work(2)
    assert machines_of(w, second) == ["m1"]
    report = list(machine.copies)
    machine.go(entry)
    w.work(3)
    assert machine.copies == report and machines_of(w, second) == ["m1", "m1"]
    assert w.status(first)["state"] == "verified"


@scenario("The operator allows a returned job")
def test_the_operator_allows_a_returned_job(world):
    w = world(ONE)
    w.parts.factory.workers["writer"]["approved"] = False
    job, machine, entry = placed(w)
    assert machine.redeem(entry)["do"] == "choose again"
    machine.give_back(entry)
    w.parts.factory.workers["writer"]["approved"] = True
    w.work(2)
    assert machines_of(w, job) == ["m1"]
    assert w.operator("allow", job=job, machine="m1")[0] == 200
    w.work()
    assert machines_of(w, job) == ["m1", "m1"]
    machine.go()
    w.work(2)
    assert w.status(job)["state"] == "verified"
    assert w.operator("allow", job=job, machine="m1")[0] == 422
