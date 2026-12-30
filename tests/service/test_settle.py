"""Only the right person settles a held attempt."""

import pytest

from testkit.steps import lost

scenario = pytest.mark.scenario


def approved(w, **approval):
    """A held attempt of a job with this approval."""
    made = w.request()
    w.approve(made, **approval)
    w.submit(made)
    w.work()
    job = made["envelope"]["job_id"]
    machine = w.holder(job)
    entry = machine.take()
    machine.redeem(entry)
    w.work()
    machine.redeem(entry)
    w.wait(days=1)
    assert w.attempts(job)[0]["state"] == "held"
    return job


def settle(w, job, name, kind="person", again=False):
    return w.decide("attempt", name=name, kind=kind, job=job, number=1, again=again, reason="the machine is gone")


def still_held(w, job):
    return w.attempts(job)[0]["state"] == "held" and bool(w.events("decision refused", job))


@scenario("The wrong person decides")
@pytest.mark.parametrize("name", ["olga", "rita", "nobody"])
def test_the_wrong_person(world, name):
    w = world()
    job = approved(w, requester=("rita", "person"))
    assert settle(w, job, name)[0] == 403 and still_held(w, job)


@scenario("One person has several roles")
def test_one_person_with_several_roles(world):
    w = world()
    w.people["operator"] = w.issuer.identity("operator", "anna", kind="person")
    job = approved(w, requester=("anna", "person"))
    status, said = settle(w, job, "anna")
    assert status == 200 and said["role"] == "approver"
    assert w.events("decision", job)[0]["body"]["role"] == "approver"


@scenario("The approver decides")
def test_the_approver_decides_without_proof(world):
    w = world()
    job = approved(w)
    assert settle(w, job, "anna")[0] == 200
    (attempt,) = w.attempts(job)
    assert (attempt["state"], attempt["closed"]) == ("closed", "decided") and len(w.places()) == 1
    (decision,) = w.events("decision", job)
    assert decision["body"]["reason"] == "the machine is gone" and decision["body"]["proven"] is None
    assert w.events("attempt closed", job)[0]["body"]["uncertain"] is True
    assert w.status(job)["state"] == "decided"


@scenario("A deputy decides")
def test_a_deputy_decides(world):
    w = world()
    job = approved(w, deputies=[("dora", "anna"), ("dirk", "somebody")])
    assert settle(w, job, "dirk")[0] == 403
    assert settle(w, job, "dora")[0] == 200
    body = w.events("decision", job)[0]
    assert (body["who"], body["body"]["role"], body["body"]["approver"]) == ("dora", "deputy", "anna")


@scenario("Only agents approved the job")
def test_the_foundry_owner_settles_what_only_agents_approved(world):
    w = world()
    job = approved(w, by=[("robot", "agent")], deputies=[("dora", "robot")])
    for name in ("anna", "dora", "robot", "olga"):
        assert settle(w, job, name)[0] == 403
    assert still_held(w, job)
    assert settle(w, job, "foundry-owner")[1]["role"] == "Foundry owner"


def test_the_foundry_owner_does_not_replace_a_person(world):
    w = world()
    job = approved(w)
    assert settle(w, job, "foundry-owner")[0] == 403 and still_held(w, job)


@scenario("An agent tries to decide")
@pytest.mark.parametrize("kind", ["agent", "client"])
def test_an_agent_does_not_decide(world, kind):
    w = world()
    job = approved(w, by=[("anna", "person"), ("robot", kind)])
    for name in ("robot", "anna"):
        assert settle(w, job, name, kind=kind)[0] == 403
    assert still_held(w, job)


def test_a_silent_approval_service_means_try_again(world):
    w = world()
    job = approved(w)
    w.parts.approval.fail("approval", "silent")
    status, said = settle(w, job, "anna")
    assert (status, said["class"]) == (503, "no effect, send again")
    assert settle(w, job, "anna")[0] == 200


def test_an_expired_approval_still_shows_who_decides(world):
    w = world()
    job = approved(w)
    w.parts.approval.jobs[job]["current"] = False
    assert settle(w, job, "anna")[0] == 200


def test_only_a_held_attempt_can_be_settled(world):
    w = world()
    job = w.job()
    assert settle(w, job, "anna")[0] == 422
    held, _, _ = lost(w)
    assert settle(w, held, "anna")[0] == 200 and settle(w, held, "anna")[0] == 422


def test_the_person_sees_the_facts(world):
    w = world()
    job = approved(w)
    status, said = w.decide("show", job=job)
    assert status == 200 and said["attempts"][0]["held"] and said["journals_missing"] == []
    assert w.decide("show", name="olga", job=job)[0] == 403
