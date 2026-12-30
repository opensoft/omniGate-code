"""Lost attempts and steps: each keeps its place and its worker copy until it is accounted for."""

import pytest

from testkit.steps import placed, running, signed_out

from .test_recovery import compare, confirm, recover

scenario = pytest.mark.scenario
ONE = {"machines": {"m1": {"kind": "linux", "slots": 5, "rings": ["alpha"], "copies": [("writer", 1), ("writer", 2)]}}}


def listed(w, job):
    return w.rows("SELECT * FROM listed WHERE job = %s ORDER BY number", job)


def decide(w, job, number=1, again=False):
    return w.decide("attempt", job=job, number=number, again=again, reason="accounted for")


def again(w, job, operation):
    w.approve(w.requests[job])
    return w.submit(w.requests[job] | {"operation": operation})


def blocked(w, machine, copy):
    """Whether a choice of this worker copy for another attempt is refused."""
    _, _, entry = placed(w)
    said = machine.redeem(entry, machine.choose(entry) | {"copy": copy})
    machine.give_back(entry)
    w.stop(entry["job"])
    return said["do"] == "choose again"


@scenario("The database has the job and has lost its attempt")
def test_a_lost_attempt_of_a_known_job(world):
    w = world()
    w.operator("freeze")
    job = w.job()
    w.operator("unfreeze")
    saved = w.backup()
    w.work()
    machine = w.holder(job)
    entry = machine.take()
    machine.redeem(entry)
    w.work()
    machine.redeem(entry)
    machine.start(entry)
    recover(w, saved)
    (held,) = w.attempts(job)
    assert held["state"] == "held" and held["rebuilt"] and held["number"] == 2
    (lost,) = listed(w, job)
    assert (lost["number"], lost["machine"], lost["copy"]) == (1, machine.name, entry["choice"]["copy"])
    assert [(p["number"], p["machine"]) for p in w.places()] == [(1, machine.name)]
    assert again(w, job, "again")[0] == 422
    w.work(3)
    assert len(w.attempts(job)) == 1
    said = machine.health()["attempts"]
    assert said[0]["do"] == "stop"


@scenario("The database has lost a sign-out")
def test_a_lost_sign_out(world):
    w = world(ONE)
    job, machine, entry = placed(w)
    saved = w.backup()
    machine.redeem(entry)
    w.work()
    assert w.parts.factory.out
    machine.journal[job, 1]["steps"].clear()
    recover(w, saved)
    (attempt,) = w.attempts(job)
    assert attempt["state"] == "held" and attempt["lists"] and listed(w, job)[0]["out"]
    assert blocked(w, machine, entry["choice"]["copy"])
    assert not w.parts.factory.reports or w.parts.factory.out
    assert decide(w, job)[0] == 200
    w.work(2)
    assert not w.parts.factory.out and w.parts.factory.signed_in[job, 1] == 1
    assert blocked(w, machine, entry["choice"]["copy"]), "the machine has proven nothing"
    machine.report_end(entry)
    assert not blocked(w, machine, entry["choice"]["copy"])


@scenario("The database has lost a choice")
@pytest.mark.parametrize("ending", ["proof", "check"])
def test_a_lost_choice(world, ending):
    w = world(ONE)
    job, machine, entry = placed(w)
    saved = w.backup()
    machine.redeem(entry)
    w.work()
    machine.redeem(entry)
    machine.start(entry)
    recover(w, saved)
    assert decide(w, job)[0] == 200
    w.work(3)
    assert not w.parts.factory.out and len(w.places()) == 1
    copy = entry["choice"]["copy"]
    assert blocked(w, machine, copy)
    if ending == "proof":
        machine.report_end(entry)
    else:
        w.operator("out", machine="m1", why="check")
        w.operator("back", machine="m1", nothing_runs=True, nothing_remains=True)
        machine.journal.clear()
        machine.health()
    assert not w.places() and not blocked(w, machine, copy)


@scenario("Another machine proves too little")
@pytest.mark.parametrize("together", [True, False])
def test_a_proof_for_one_attempt_says_nothing_about_another(world, together):
    w = world()
    job, m1, first = placed(w)
    saved = w.backup()
    m1.give_back(first)
    w.work()
    second = w.machines["m2"].take()
    m2 = w.machines["m2"]
    m2.redeem(second)
    w.work()
    m2.redeem(second)
    m2.start(second)
    w.restore(saved)
    if together:
        for machine in (m1, m2):
            machine.send_journal()
        w.work()
    else:
        compare(w, "m1")
        compare(w, "m2")
    # Attempt 1 is still open in the database, so it is the one that lists attempt 2. The
    # proof in the first journal does not close it, whichever journal comes first.
    (held,) = w.attempts(job)
    assert held["number"] == 1 and held["proof"] == "never started" and not held["rebuilt"]
    m1.report_end(first)
    m1.give_back(first)
    assert w.attempts(job)[-1]["state"] == "held"
    assert [(p["number"], p["machine"]) for p in w.places()] == [(2, "m2")]
    confirm(w)
    w.work(3)
    assert len([a for a in w.attempts(job) if a["state"] != "closed"]) == 1
    choice = second["choice"]["copy"]
    _, machine, entry = placed(w)
    while machine is not m2:
        _, machine, entry = placed(w)
    assert m2.redeem(entry, m2.choose(entry) | {"copy": choice})["do"] == "choose again"


@scenario("Several lost jobs used one worker copy")
def test_five_lost_jobs_with_one_worker_copy(world):
    plan = {"machines": {"m1": {"kind": "linux", "slots": 1, "rings": ["alpha"], "copies": [("writer", 1)]}}}
    w = world(plan)
    saved = w.backup()
    jobs, m1 = [], w.machines["m1"]
    for n in range(5):
        job, _, entry = running(w)
        jobs.append(job)
        if n < 4:
            m1.work(entry)
            m1.report_result(entry)
            m1.report_end(entry)
            w.work(3)
    w.restore(saved)
    compare(w)
    for job in jobs:
        (attempt,) = w.attempts(job)
        assert attempt["state"] == "held" and attempt["rebuilt"] and attempt["number"] == 2
        assert len(listed(w, job)) == 1
    assert [(p["job"], p["number"]) for p in w.places()] == [(jobs[4], 1)]
    assert confirm(w)[0] == 200
    other = w.job()
    assert not w.attempts(other)
    assert max(w.observer.starts.values()) == 1


@scenario("The factory has no open sign-out")
def test_the_end_is_reported_again(world):
    w = world(ONE)
    saved = w.backup()
    job, machine, entry = running(w)
    machine.work(entry)
    machine.report_result(entry)
    machine.report_end(entry)
    w.work(3)
    assert w.parts.factory.ended[job, 1] == 1 and not w.parts.factory.out
    recover(w, saved)
    assert listed(w, job)[0]["out"] is False
    decide(w, job, 2)
    w.work(2)
    assert w.parts.factory.ended[job, 1] == 2 and w.parts.factory.signed_in[job, 1] == 1
    assert not w.rows("SELECT * FROM messages WHERE confirmed IS NULL AND part = 'factory'")


@scenario("A result arrives for an attempt that lost a step")
def test_a_result_of_an_attempt_that_lost_a_step(world):
    w = world(ONE)
    job, machine, entry = placed(w)
    saved = w.backup()
    machine.redeem(entry)
    w.work()
    machine.redeem(entry)
    machine.start(entry)
    recover(w, saved)
    machine.work(entry)
    assert machine.report_result(entry)["result"] == "recorded"
    machine.report_end(entry)
    w.work(3)
    said = w.decide("show", job=job)[1]
    assert said["results"][0]["state"] == "recorded" and said["results"][0]["body"]["exit"] == 0
    assert not w.status(job)["outcome"]["verified"] and w.attempts(job)[0]["state"] == "held"
    assert decide(w, job)[0] == 200


@scenario("The end is proven and the sign-out is still open")
def test_a_proven_end_with_an_open_sign_out(world):
    w = world(ONE)
    job, machine, entry = placed(w)
    saved = w.backup()
    machine.redeem(entry)
    w.work()
    machine.redeem(entry)
    machine.start(entry)
    machine.close(entry)
    recover(w, saved)
    assert not w.places() and w.parts.factory.out
    copy = entry["choice"]["copy"]
    assert blocked(w, machine, copy)
    decide(w, job)
    w.work(2)
    assert not blocked(w, machine, copy)


@scenario("The service restarts between the choice and the input")
def test_a_restart_between_the_choice_and_the_input(world):
    w = world()
    job, machine, entry = placed(w)
    w.parts.factory.always("sign_out", "silent")
    machine.redeem(entry)
    before = w.attempts(job)[0]["choice"]
    w.restart()
    w.work()
    w.parts.factory.heal()
    w.restart()
    w.work()
    assert w.attempts(job)[0]["choice"] == before
    asked = [b for c, b in w.parts.factory.seen if c == "sign_out"]
    assert len({str(sorted(b.items())) for b in asked}) == 1
    assert machine.redeem(entry)["do"] == "start"
    assert w.observer.counts()["permits_that_released_input"] == 1


def test_a_reconstructed_number_is_above_every_number_shown(world):
    w = world()
    saved = w.backup()
    job, m1, first = placed(w)
    m1.give_back(first)
    w.work()
    m2 = w.machines["m2"]
    second = m2.take()
    w.restore(saved)
    compare(w, "m1")
    assert [a["number"] for a in w.attempts(job)] == [2]
    compare(w, "m2")
    assert [a["number"] for a in w.attempts(job)] == [3] and second
    assert {x["under"] for x in listed(w, job)} == {3}
    confirm(w)
    decide(w, job, 3, again=True)
    m2.report_end(second)
    assert again(w, job, "again")[0] == 200
    w.health()
    w.work(2)
    assert [a["number"] for a in w.attempts(job)] == [3, 4]


def test_a_place_that_a_lost_attempt_needs_may_exceed_a_limit(world):
    plan = {"machines": {"m1": {"kind": "linux", "slots": 1, "rings": ["alpha"], "copies": [("writer", 1), ("writer", 2)]}}}
    w = world(plan)
    first, machine, entry = placed(w)
    saved = w.backup()
    machine.give_back(entry)
    second, _, other = signed_out(w)
    machine.redeem(other)
    machine.start(other)
    w.restore(saved)
    compare(w)
    assert [p["job"] for p in w.places()] == [second]
    confirm(w)
    third = w.job()
    assert not w.attempts(third) and first


def test_two_recoveries_in_a_row(world):
    w = world(ONE)
    saved = w.backup()
    job, machine, entry = running(w)
    w.restore(saved)
    compare(w)
    later = w.backup()
    w.health()
    w.restore(later)
    assert w.rows("SELECT recovery FROM run") == [{"recovery": 3}]
    compare(w)
    assert len(w.attempts(job)) == 1 and len(listed(w, job)) == 1 and len(w.places()) == 1
    assert confirm(w)[0] == 200
    machine.report_end(entry)
    decide(w, job, 2)
    w.work(2)
    assert not w.places() and not w.parts.factory.out
