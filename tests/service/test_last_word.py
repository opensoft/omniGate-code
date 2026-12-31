"""The service has the last word before a start, and remembers that it said so."""

import pytest

from omnigate.service import moments
from testkit.crash import Points, Stopped
from testkit.machine import Lost
from testkit.steps import placed, released, running, signed_out

from .test_recovery import compare, confirm, recover

scenario = pytest.mark.scenario


def attempt(w, job):
    return w.attempts(job)[-1]


def freed(w, job):
    return len(w.events("place released", job))


@scenario("The start may go ahead")
def test_nothing_has_changed(world):
    w = world()
    job, machine, entry = released(w)
    said = machine.ask(entry)
    assert said == {"job": job, "number": 1, "do": "go on"}
    row = attempt(w, job)
    assert row["allowed"] == w.clock.now() and row["started"] is None
    assert len(w.events("start allowed", job)) == 1


def test_the_attempt_about_to_start_gets_one_answer_only(world):
    w = world()
    job, machine, entry = released(w)
    machine.write("something")
    said = machine.health(start=entry)
    assert said["start"]["do"] == "go on" and said["attempts"] == []


CHANGES = {
    "a stop": lambda w, job, m: w.stop(job),
    "the approval ends": lambda w, job, m: w.parts.approval.jobs[job].update(current=False),
    "the lease ends": lambda w, job, m: w.parts.enrollment.leases[m.name].update(current=False),
    "the sign-out ends": lambda w, job, m: w.parts.factory.out.clear(),
    "the worker is not approved": lambda w, job, m: w.parts.factory.workers["writer"].update(approved=False),
    "the evidence ends": lambda w, job, m: w.parts.evidence.machines[m.name]["escape"].update(passed=False),
    "the machine is out": lambda w, job, m: w.operator("out", machine=m.name, why="a test"),
    "the start deadline": lambda w, job, m: w.clock.pass_(1200),
    "a silent factory": lambda w, job, m: w.parts.factory.always("confirm", "silent"),
    "a silent approval service": lambda w, job, m: w.parts.approval.always("approval", "silent"),
    "a recovery": lambda w, job, m: w.operator("restored"),
}


@scenario("The attempt was held in the meantime")
@pytest.mark.parametrize("change", CHANGES)
def test_something_has_changed(world, change):
    w = world()
    job, machine, entry = released(w)
    done = CHANGES[change](w, job, machine)
    assert not isinstance(done, tuple) or done[0] == 200, done
    said = machine.ask(entry)
    assert said["do"] == "stop" and said["reason"]
    assert attempt(w, job)["allowed"] is None and not w.events("start allowed", job)
    assert not machine.start(entry) and w.observer.starts[job] == 0


def test_the_start_deadline_counts_and_not_the_end_of_the_permit(world):
    w = world()
    job, machine, entry = released(w)
    body = entry["permit"]["body"]
    expires = w.rows("SELECT expires FROM permits WHERE job = %s", job)[0]["expires"]
    assert expires < body["start_by"]
    w.clock.pass_(moments.age(w.clock.now(), expires))
    assert machine.redeem(entry)["do"] == "stop"
    assert machine.start(entry) and w.observer.starts[job] == 1


def test_a_freeze_by_an_operator_does_not_stop_a_start(world):
    w = world()
    job, machine, entry = released(w)
    w.operator("freeze")
    assert machine.start(entry) and w.observer.starts[job] == 1


@pytest.mark.parametrize("which", ["never redeemed", "of another machine", "unknown"])
def test_an_attempt_without_input_gets_no_leave(world, which):
    w = world()
    job, machine, entry = signed_out(w) if which == "never redeemed" else released(w)
    who = next(m for m in w.machines.values() if m is not machine) if which == "of another machine" else machine
    said = who.health(start=entry if which != "unknown" else {"job": "job-unknown", "number": 1})["start"]
    assert said["do"] == "stop" and attempt(w, job)["allowed"] is None


@scenario("A machine denies a start that was allowed")
def test_a_machine_that_denies_an_allowed_start(world):
    w = world()
    job, machine, entry = released(w)
    assert machine.start(entry)
    said = machine.call("ended", {"attempt": {"job": job, "number": 1}, "proof": machine.never()})[1]
    assert (said["proof"], said.get("later")) == (False, False)
    row = attempt(w, job)
    assert row["state"] == "held" and "may have started" in row["held"] and row["proof"] is None and freed(w, job) == 0
    w.health()
    w.work(3)
    assert len(w.attempts(job)) == 1
    shown = w.decide("show", job=job)[1]
    assert [a["may_have_started"] for a in shown["attempts"]] == [True]


def test_a_person_sees_when_nothing_can_have_started(world):
    w = world()
    job, machine, entry = signed_out(w)
    assert [a["may_have_started"] for a in w.decide("show", job=job)[1]["attempts"]] == [False]


@scenario("A machine asks for its input again after that")
def test_no_input_after_the_last_word(world):
    w = world()
    job, machine, entry = released(w)
    assert machine.ask(entry)["do"] == "go on"
    before = w.observer.counts()["answers_with_input"]
    status, said = machine.call("redeem", {
        "permit": entry["permit"], "proof": machine.proof(entry["permit"], entry["nonce"]),
        "nonce": entry["nonce"], "choice": entry["choice"],
    })
    assert status == 409 and said["do"] == "stop" and said["start_allowed"] is True and "inputs" not in said
    assert w.observer.counts()["answers_with_input"] == before and attempt(w, job)["state"] == "open"


def test_the_words_about_an_allowed_start_come_with_every_later_refusal(world):
    w = world()
    job, machine, entry = released(w)
    machine.ask(entry)
    w.stop(job)
    w.clock.pass_(600)
    assert machine.redeem(entry)["start_allowed"] is True
    w.health()
    other = placed(w)[2]
    assert "start_allowed" not in w.holder(other["job"]).redeem(other)


@scenario("The answer before the start is lost")
def test_the_same_report_gets_the_same_answer(world):
    w = world()
    job, machine, entry = released(w)
    for _ in range(2):
        machine.lose = ["health"]
        with pytest.raises(Lost):
            machine.start(entry)
        w.clock.pass_(5)
    first = attempt(w, job)["allowed"]
    assert machine.start(entry) and w.observer.starts[job] == 1
    assert attempt(w, job)["allowed"] == first


def test_the_same_report_after_a_new_line_is_told_to_stop(world):
    w = world()
    job, machine, entry = released(w)
    assert machine.ask(entry)["do"] == "go on"
    machine.write("something")
    said = machine.ask(entry)
    assert said["do"] == "stop" and "already" in said["reason"]


def test_the_same_report_is_judged_again(world):
    w = world()
    job, machine, entry = released(w)
    assert machine.ask(entry)["do"] == "go on"
    w.stop(job)
    assert machine.ask(entry)["do"] == "stop"


@pytest.mark.parametrize("point", ["before the change is final", "after the change, before the mark", "after the mark, before the answer"])
def test_the_service_stops_around_its_last_word(world, point):
    """The words are stored before they leave, so a stop on the way changes nothing about them."""
    w = world()
    job, machine, entry = released(w)
    machine.health()
    # The first change of this call stores the report, and the second one stores the last word.
    order = ["before the change is final", "after the change, before the mark", "after the mark, before the answer"]
    with pytest.raises(Stopped), Points(len(order) + order.index(point) + 1).watch(w.service):
        machine.ask(entry)
    w.restart()
    known = attempt(w, job)["allowed"] is not None
    assert known == (point != "before the change is final")
    assert machine.start(entry) and w.observer.starts[job] == 1


@scenario("The start meets a recovery")
def test_a_forgotten_stop_does_not_let_a_start_through(world):
    w = world()
    job, machine, entry = released(w)
    saved = w.backup()
    w.stop(job)
    w.restore(saved)
    assert w.status(job)["stop"]["requested"] is None
    said = machine.ask(entry)
    assert said["do"] == "stop"
    assert not machine.start(entry) and w.observer.starts[job] == 0


def test_a_recovery_that_forgot_the_last_word_finds_it_in_the_journal(world):
    w = world()
    job, machine, entry = released(w)
    saved = w.backup()
    assert machine.start(entry)
    w.restore(saved)
    machine.health()
    machine.send_journal()
    w.work(2)
    row = attempt(w, job)
    assert row["state"] == "held" and w.observer.starts[job] == 1
    machine.call("ended", {"attempt": {"job": job, "number": 1}, "proof": machine.never()})
    w.work()
    assert attempt(w, job)["state"] == "held" and len(w.attempts(job)) == 1


def test_the_records_keep_what_was_allowed(world):
    import psycopg

    w = world()
    job, machine, entry = running(w)
    for change in ("allowed = NULL, asked = NULL", "asked = 'x'", "allowed = '2026-01-05T09:00:00Z'"):
        with pytest.raises(psycopg.errors.IntegrityConstraintViolation), w.service.store.change() as tx:
            tx.conn.execute(f"UPDATE attempts SET {change} WHERE job = %s", [job])
    assert machine and entry


def deny(machine, job, **more):
    return machine.call("ended", {"attempt": {"job": job, "number": 1}, "proof": machine.never() | more})[1]


@pytest.mark.parametrize("lost", ["the last word", "the last word and the start"])
@pytest.mark.parametrize("stopped", [False, True])
def test_a_denied_start_does_not_count_after_the_last_word_was_lost(world, lost, stopped):
    w = world()
    job, machine, entry = released(w)
    saved = w.backup()
    assert machine.start(entry)
    if lost == "the last word and the start":
        machine.report_start(entry)
    recover(w, saved)
    if stopped:
        w.stop(job)
    said = deny(machine, job)
    assert (said["proof"], said["later"]) == (False, False)
    w.work(2)
    row = attempt(w, job)
    assert (row["state"], row["proof"], freed(w, job)) == ("held", None, 0)
    shown = w.decide("show", job=job)[1]
    assert [a["may_have_started"] for a in shown["attempts"]] == [True]
    assert [a["may_have_started"] for a in shown["listed"]] == [True]
    # What really happened still counts.
    assert machine.report_end(entry)["proof"] is True and freed(w, job) == 1


@pytest.mark.parametrize("sent", ["before its journal", "with its journal", "after its journal"])
def test_a_denied_start_before_the_comparison(world, sent):
    """The proof counts as before a recovery. The comparison then finds the start in the journal."""
    w = world()
    job, machine, entry = released(w)
    saved = w.backup()
    assert machine.start(entry)
    w.restore(saved)
    if sent == "before its journal":
        deny(machine, job)
    if sent == "with its journal":
        entry["proof"] = machine.never()
    machine.health()
    machine.send_journal()
    if sent == "after its journal":
        deny(machine, job)
    compare(w, *(name for name in w.machines if name != machine.name))
    assert confirm(w)[0] == 200
    assert w.decide("go_on", job=job)[0] == 200
    w.health()
    w.work(3)
    open_ones = [a for a in w.attempts(job) if a["state"] != "closed"]
    assert [(a["state"], a["lists"]) for a in open_ones] == [("held", True)] and w.observer.starts[job] == 1
    assert [(p["number"], p["machine"]) for p in w.places()] == [(1, machine.name)], "its place is not free"
    shown = w.decide("show", job=job)[1]
    assert [(a["number"], a["may_have_started"]) for a in shown["listed"]] == [(1, True)]
    assert shown["attempts"][0]["may_have_started"] is True


def test_a_denied_start_of_an_attempt_that_was_lost_completely(world):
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
    assert machine.start(entry)
    recover(w, saved)
    assert deny(machine, job)["proof"] is False
    assert [(p["number"], p["machine"]) for p in w.places()] == [(1, machine.name)]
    assert [a["may_have_started"] for a in w.decide("show", job=job)[1]["listed"]] == [True]
    assert machine.report_end(entry)["proof"] is True and not w.places()


def test_a_lost_input_that_never_came_still_counts_after_a_recovery(world):
    """Nothing in the journal speaks of a start, so the proof is as good as before."""
    w = world()
    job, machine, entry = signed_out(w)
    saved = w.backup()
    machine.lose = ["redeem"]
    with pytest.raises(Lost):
        machine.redeem(entry)
    recover(w, saved)
    assert deny(machine, job)["proof"] is True


@scenario("The attempt was held in the meantime")
def test_an_attempt_that_a_decision_closed_gets_no_leave(world):
    w = world()
    job, machine, entry = released(w)
    w.clock.pass_(1200)
    w.work()
    assert attempt(w, job)["state"] == "held"
    assert w.decide("attempt", job=job, number=1, again=False, reason="it took too long")[0] == 200
    assert attempt(w, job)["state"] == "closed"
    said = machine.ask(entry)
    assert said["do"] == "stop" and attempt(w, job)["allowed"] is None
    assert not machine.start(entry) and w.observer.starts[job] == 0


@scenario("A machine denies a start that was allowed")
def test_a_denied_start_needs_a_decision_and_a_new_approval(world):
    w = world()
    job, machine, entry = released(w)
    assert machine.start(entry)
    deny(machine, job)
    assert w.decide("attempt", job=job, number=1, again=True, reason="it may run again")[0] == 200
    w.health()
    w.work(3)
    assert len(w.attempts(job)) == 1, "a new approval is still missing"
    w.approve(w.requests[job])
    w.submit(w.requests[job] | {"operation": "op-again"})
    w.health()
    w.work()
    assert len(w.attempts(job)) == 2


def test_a_machine_that_lost_its_newest_lines_starts_nothing_again(world):
    """The disk goes back to just after "about to start". The service cannot tell, so the machine has to."""
    w = world()
    job, machine, entry = released(w)
    machine.lose = ["health"]
    with pytest.raises(Lost):
        machine.start(entry)
    disk = machine.save()
    assert machine.start(entry) and w.observer.starts[job] == 1
    machine.set_back(disk)
    entry = machine.journal[job, 1]
    assert machine.ask(entry)["do"] == "go on"
    assert not machine.start(entry) and w.observer.starts[job] == 1
    assert machine.close(entry)["what"] == "ended" and entry["proof"]["command"] == "may have run"
