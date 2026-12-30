"""A stop ends the job. A request to stop is not yet a confirmed stop."""

import pytest

from testkit.steps import placed, released, running, signed_out

scenario = pytest.mark.scenario


@scenario("A job is stopped while it waits")
def test_a_waiting_job_is_stopped(world):
    w = world()
    made = w.request()
    w.submit(made)
    job = made["envelope"]["job_id"]
    status, said = w.stop(job)
    assert status == 200 and (said["state"], said["stop"]["confirmed"]) == ("stopped", True)
    w.work(3)
    assert not w.attempts(job)


@scenario("A job is stopped before it starts")
@pytest.mark.parametrize("point", ["not launched", "placed", "chosen"])
def test_a_job_is_stopped_before_its_start(world, point):
    w = world({"push": True}) if point == "not launched" else world()
    if point == "not launched":
        w.parts.launcher.says |= {"available": False}
        job = w.job()
    else:
        job, machine, entry = placed(w)
    if point == "chosen":
        w.parts.factory.always("sign_out", "silent")
        machine.redeem(entry)
        w.work()
    said = w.stop(job)[1]
    assert (said["state"], said["stop"]["confirmed"]) == ("stopped", True)
    assert w.attempts(job)[0]["closed"] == "never started" and not w.places()
    w.parts.factory.heal()
    w.health()
    w.work(3)
    assert len(w.attempts(job)) == 1 and w.parts.approval.jobs[job]["current"]
    assert not w.observer.starts and not w.observer.releases


def test_a_stop_after_the_sign_out_waits_for_proof_or_expiry(world):
    w = world()
    job, machine, entry = signed_out(w)
    said = w.stop(job)[1]
    assert (said["state"], said["stop"]["confirmed"]) == ("open", False)
    assert machine.redeem(entry)["do"] == "stop"
    machine.give_back(entry)
    said = w.status(job)
    assert (said["state"], said["stop"]["confirmed"]) == ("stopped", True)
    w.work(2)
    assert w.parts.factory.signed_in[job, 1] == 1


def test_a_repeated_stop_has_no_further_effect(world):
    w = world()
    job, _, _ = running(w)
    first = w.stop(job)
    w.clock.pass_(60)
    assert w.stop(job) == first and len(w.events("stop requested", job)) == 1


def test_a_new_approval_does_not_change_a_stop(world):
    w = world()
    job, _, _ = placed(w)
    w.stop(job)
    w.approve(w.requests[job])
    assert w.submit(w.requests[job] | {"operation": "again"})[0] == 422
    w.work(2)
    assert len(w.attempts(job)) == 1


@scenario("A stop request meets a finished job")
def test_a_stop_meets_a_result(world):
    w = world()
    job, machine, entry = running(w)
    machine.work(entry)
    w.stop(job)
    machine.report_result(entry)
    machine.report_end(entry)
    w.work(3)
    said = w.status(job)
    assert said["state"] == "verified" and said["stop"]["requested"] and said["outcome"]["verified"]
    assert len(w.events("job ended", job)) == 1 and len(w.events("place released", job)) == 1
    assert w.events("stop requested", job) and w.events("result verified", job)
    assert w.parts.approval.outcomes[job] == ["verified"]


@scenario("A stop meets a result that nobody has checked")
@pytest.mark.parametrize("ending", ["confirmed", "rejected", "decision"])
def test_a_stop_meets_an_unchecked_result(world, ending):
    w = world()
    w.parts.domain.always("check", "silent")
    job, machine, entry = running(w)
    machine.work(entry)
    w.stop(job)
    machine.report_result(entry)
    machine.report_end(entry)
    w.work(3)
    assert w.status(job)["state"] == "held" and len(w.events("place released", job)) == 1
    if ending == "decision":
        w.decide("attempt", job=job, number=1, again=True, reason="nobody answers")
    else:
        w.parts.domain.answer = ending
    w.parts.domain.heal()
    w.work(3)
    assert w.status(job)["state"] == ("verified" if ending == "confirmed" else "stopped")
    w.approve(w.requests[job])
    assert w.submit(w.requests[job] | {"operation": "again"})[0] == 422
    assert len(w.attempts(job)) == 1


def test_a_stop_after_the_release_does_not_free_the_place(world):
    w = world()
    job, _, _ = released(w)
    w.stop(job)
    w.work(2)
    assert len(w.places()) == 1 and not w.status(job)["stop"]["confirmed"]
