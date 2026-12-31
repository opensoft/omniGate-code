"""What closes an attempt, what holds it, and what frees a place and a worker copy."""

import pytest

from omnigate.service import closing
from testkit.machine import Lost
from testkit.steps import lost, placed, released, running, signed_out

scenario = pytest.mark.scenario


def attempt(w, job):
    return w.attempts(job)[-1]


def freed(w, job):
    return len(w.events("place released", job))


@scenario("A permit expires unused")
@pytest.mark.parametrize("point", [placed, signed_out])
def test_an_unused_permit_expires(world, point):
    w = world()
    job, machine, entry = point(w)
    w.clock.pass_(600)
    closing.timers(w.service)
    assert (attempt(w, job)["state"], attempt(w, job)["closed"]) == ("closed", "never started")
    assert freed(w, job) == 1 and machine.redeem(entry)["do"] == "stop"
    closing.timers(w.service)
    assert freed(w, job) == 1


@scenario("A result was refused")
def test_a_refused_result_holds_the_attempt(world):
    w = world()
    job, machine, entry = running(w)
    machine.work(entry, ring="beta")
    assert machine.report_result(entry)["result"] == "refused"
    machine.report_end(entry)
    w.work(3)
    assert attempt(w, job)["state"] == "held" and freed(w, job) == 1
    assert len(w.attempts(job)) == 1 and w.status(job)["state"] == "held"


@scenario("A reachable machine reports no start")
def test_no_report_of_a_start(world):
    w = world()
    job, machine, _ = released(w)
    for _ in range(18):
        w.wait(100)
        machine.health()
    assert attempt(w, job)["state"] == "held" and "start deadline" in attempt(w, job)["held"]
    assert w.events("alert", job) and w.decide("attempt", job=job, number=1, again=False, reason="gone")[0] == 200


def test_no_proven_end_before_the_run_deadline(world):
    w = world()
    job, machine, _ = running(w)
    for _ in range(50):
        w.wait(100)
        said = machine.health()
    assert "run deadline" in attempt(w, job)["held"]
    assert said["attempts"][0]["do"] == "stop"


@scenario("The input never arrived")
def test_a_machine_proves_that_the_input_never_arrived(world):
    w = world()
    job, machine, entry = signed_out(w)
    with pytest.raises(Lost):
        machine.redeem(entry, lose=True)
    machine.report_end(entry)
    assert attempt(w, job)["closed"] == "never started" and freed(w, job) == 1
    w.work(2)
    assert [a["number"] for a in w.attempts(job)] == [1, 2]
    assert not machine.start(entry)


@scenario("The input may still be on its way")
def test_an_open_journal_proves_nothing(world):
    w = world()
    job, machine, entry = signed_out(w)
    with pytest.raises(Lost) as gone:
        machine.redeem(entry, lose=True)
    said = machine.report_end(entry, machine.never() | {"journal_closed": False})
    assert said["proof"] is False
    w.wait(60, passes=2)
    assert attempt(w, job)["state"] == "open" and freed(w, job) == 0 and len(w.attempts(job)) == 1
    # The answer was only slow. The machine starts, and nobody else does.
    assert machine.redeemed(entry, *gone.value.answer)["do"] == "start" and machine.start(entry)
    machine.report_start(entry)
    machine.work(entry)
    machine.report_result(entry)
    machine.report_end(entry)
    w.work(3)
    assert w.status(job)["state"] == "verified" and len(w.attempts(job)) == 1
    assert [other.take() for other in w.machines.values()] == [None, None]
    assert w.observer.starts == {job: 1}


@scenario("The machine received the input and refused it")
def test_a_machine_refuses_its_input(world):
    w = world()
    job, machine, entry = released(w)
    entry["input"]["inputs"] = {"text": "damaged"}
    assert not machine.start(entry)
    machine.report_end(entry)
    w.work(2)
    assert attempt(w, job)["state"] == "held" and freed(w, job) == 1 and len(w.attempts(job)) == 1
    assert w.decide("attempt", job=job, number=1, again=True, reason="damaged input")[0] == 200
    w.work(2)
    assert len(w.attempts(job)) == 1


@scenario("A stopped job has no result")
def test_a_stopped_job_closes_with_the_proven_end(world):
    w = world()
    job, machine, entry = running(w)
    w.stop(job)
    assert machine.health()["attempts"][0]["do"] == "stop"
    machine.report_end(entry)
    assert attempt(w, job)["closed"] == "stopped" and freed(w, job) == 1
    status = w.status(job)
    assert status["state"] == "stopped" and status["stop"]["confirmed"]


@scenario("The machine is cut off after the redemption")
@pytest.mark.parametrize("point, why", [(released, "start deadline"), (running, "does not answer")])
def test_a_machine_that_is_cut_off(world, point, why):
    w = world()
    job, _, _ = point(w)
    w.wait(3600)
    assert attempt(w, job)["state"] == "held" and why in attempt(w, job)["held"]
    w.wait(days=3, passes=3)
    assert len(w.places()) == 1 and len(w.attempts(job)) == 1


@scenario("The work has ended but nobody has decided")
def test_a_proven_end_frees_the_place_and_nothing_else(world):
    w = world()
    job, machine, entry = lost(w)
    machine.report_end(entry)
    w.work(2)
    assert freed(w, job) == 1 and attempt(w, job)["state"] == "held" and len(w.attempts(job)) == 1


@scenario("Proof arrives after the decision")
def test_a_proof_after_the_decision(world):
    w = world()
    job, machine, entry = lost(w)
    w.decide("attempt", job=job, number=1, again=False, reason="lost")
    w.work(2)
    assert freed(w, job) == 0 and not w.rows("SELECT * FROM taken WHERE freed IS NOT NULL")
    before = w.status(job)
    machine.report_end(entry)
    machine.report_end(entry)
    w.work()
    assert freed(w, job) == 1 and w.rows("SELECT * FROM taken WHERE freed IS NOT NULL")
    assert w.status(job) == before | {"stop": before["stop"]} and attempt(w, job)["closed"] == "decided"


@scenario("Something of the attempt may remain")
def test_an_end_with_remains_frees_nothing(world):
    plan = {
        "rings": {
            "alpha": {"source": "source-alpha", "tenant": "tenant-alpha", "mode": "private", "data": "released"},
            "beta": {"source": "source-beta", "tenant": "tenant-beta", "mode": "private", "data": "released"},
        },
        "machines": {"m1": {"kind": "linux", "slots": 1, "rings": ["alpha", "beta"], "copies": [("writer", 1), ("writer", 2)]}},
    }
    w = world(plan)
    job, machine, entry = running(w)
    machine.work(entry)
    machine.report_result(entry)
    machine.report_end(entry, machine.ended(clean=False))
    w.work(2)
    assert w.status(job)["state"] == "verified" and freed(w, job) == 0
    assert not w.rows("SELECT * FROM taken WHERE freed IS NOT NULL")
    other = w.job(ring="beta")
    assert not w.attempts(other)
    machine.report_end(entry, machine.ended())
    w.work(2)
    assert freed(w, job) == 1 and w.attempts(other)


def test_a_proof_for_another_number_or_machine_frees_nothing(world):
    w = world()
    job, machine, entry = running(w)
    other = next(m for m in w.machines.values() if m is not machine)
    for who, number in ((other, 1), (machine, 2)):
        who.call("ended", {"attempt": {"job": job, "number": number}, "proof": machine.ended()})
    assert freed(w, job) == 0 and attempt(w, job)["state"] == "open" and entry


def test_a_machine_that_reported_a_start_cannot_say_it_never_started(world):
    w = world()
    job, machine, entry = running(w)
    said = machine.report_end(entry, machine.never())
    assert (said["proof"], said["later"]) == (False, False)
    assert attempt(w, job)["state"] == "held" and freed(w, job) == 0


# Alerts


@scenario("Nobody answers")
def test_an_alert_is_repeated_and_nothing_else_happens(world):
    w = world()
    job, machine, _ = lost(w)
    before = w.attempts(job)[0], w.places(), w.status(job)
    alerts = len(w.events("alert", job))
    for n in range(1, 4):
        w.wait(900)
        assert len(w.events("alert", job)) == alerts + n
    after = w.attempts(job)[0], w.places(), w.status(job)
    assert before[0] | {"alert": None} == after[0] | {"alert": None} and before[1:] == after[1:]
    assert machine


USED = {"seconds": 3, "cpu_ms": 900, "peak_memory": 4096}


CONTRADICTIONS = [
    {"command": "ran"}, {"command": "may have run"}, {"ended_by": "its own end"}, {"used": USED},
    {"command": "ran", "input_received": True},
]


@pytest.mark.parametrize("more", CONTRADICTIONS)
def test_a_proof_that_contradicts_itself_closes_nothing(world, more):
    """It says that the work never started, and also what its command did."""
    w = world()
    job, machine, entry = released(w)
    said = machine.report_end(entry, machine.never() | more)
    assert (said["proof"], said.get("later")) == (False, False)
    w.health()
    w.work(3)
    row = attempt(w, job)
    assert (row["state"], row["proof"], freed(w, job)) == ("held", None, 0) and "says that the work never started" in row["held"]
    assert len(w.attempts(job)) == 1, "no further attempt without a decision and a new approval"
    # A denial without those words comes too late. Whoever decides sees that the command may have started.
    said = machine.report_end(entry, machine.never())
    w.work(3)
    assert (said["proof"], said.get("later")) == (False, False)
    assert (attempt(w, job)["state"], freed(w, job), len(w.attempts(job))) == ("held", 0, 1)
    assert w.decide("show", job=job)[1]["attempts"][0]["may_have_started"] is True
    # The right proof still counts, and it cannot be taken back.
    assert machine.report_end(entry, machine.ended(command="ran"))["proof"] is True
    assert machine.report_end(entry, machine.never())["proof"] is False
    assert (attempt(w, job)["state"], freed(w, job)) == ("held", 1)


def test_work_that_left_something_behind_cannot_become_work_that_never_started(world):
    w = world()
    job, machine, entry = released(w)
    assert machine.report_end(entry, machine.ended(nothing_remains=False))["proof"] is True and freed(w, job) == 0
    assert machine.report_end(entry, machine.never())["proof"] is False
    w.work(2)
    assert (attempt(w, job)["state"], freed(w, job), len(w.attempts(job))) == ("held", 0, 1)


@pytest.mark.parametrize("how, more", [
    *(("ended", more) for more in CONTRADICTIONS),
    *(("return", more) for more in [*CONTRADICTIONS, {"input_received": True}, {"what": "ended"}]),
])
def test_words_about_a_permit_that_was_never_redeemed_do_not_keep_it_from_expiring(world, how, more):
    """The service's own records show that no input was released, whatever the machine says."""
    w = world()
    job, machine, entry = placed(w)
    proof = machine.never() | more
    said = machine.report_end(entry, proof) if how == "ended" else machine.give_back(entry, proof=proof)[1]
    assert (said["proof"], said["later"]) == (False, False)
    row = attempt(w, job)
    assert (row["state"], row["proof"], row["ending"], freed(w, job)) == ("open", None, None, 0)
    w.wait(900)
    assert w.attempts(job)[0]["closed"] == "never started" and freed(w, job) == 1
    w.health()
    w.work(2)
    assert len(w.attempts(job)) == 2, "the approval still allows a further attempt"


def test_such_words_count_when_a_recovery_may_have_lost_a_redemption(world):
    w = world()
    job, machine, entry = placed(w)
    saved = w.backup()
    w.job()
    w.restore(saved)
    machine.health()
    status, said = machine.give_back(entry, proof=machine.never() | {"command": "ran"})
    assert status == 422 and said["proof"] is False
    row = attempt(w, job)
    assert row["state"] == "held" and row["may_have_started"] is True and freed(w, job) == 0


def test_a_proof_may_say_that_the_command_did_not_run(world):
    w = world()
    job, machine, entry = released(w)
    assert machine.report_end(entry, machine.never() | {"command": "did not run"})["proof"] is True
    assert w.attempts(job)[0]["closed"] == "never started" and freed(w, job) == 1
