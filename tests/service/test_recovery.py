"""A freeze after a recovery lasts until everything is accounted for."""

import pytest

from testkit.steps import lost, placed, released, running, signed_out

scenario = pytest.mark.scenario
IN, OUT = "in service", "out of service"


def run(w):
    return w.rows("SELECT * FROM run")[0]


def compare(w, *names):
    """Each named machine sends its journal, and the service compares it."""
    for name in names or w.machines:
        said = w.machines[name].health()
        assert said.get("send") == "journal"
        w.machines[name].send_journal()
    w.work()


def confirm(w, **states):
    states = {name: states.get(name, IN) for name in w.machines}
    return w.operator("confirm", machines=states)


def recover(w, saved=None):
    """Restore, or only report a restore. Then compare everything and let the operator confirm."""
    w.restore(saved) if saved else w.operator("restored")
    compare(w)
    status, said = confirm(w)
    assert status == 200, said


@scenario("The database is restored to an earlier time")
def test_a_restore_from_before_a_redemption(world):
    w = world()
    job, machine, entry = signed_out(w)
    saved = w.backup()
    assert machine.redeem(entry)["do"] == "start"
    w.restore(saved)
    assert run(w)["recovering"] and run(w)["recovery"] == 2
    said = machine.redeem(entry)
    assert said["do"] == "stop" and "before a recovery" in said["reason"]
    compare(w)
    (attempt,) = w.attempts(job)
    assert attempt["state"] == "held" and attempt["lists"] and len(w.places()) == 1


@scenario("The service restarts before the comparison is done")
def test_a_restart_does_not_end_the_freeze(world):
    w = world()
    saved = w.backup()
    w.health()
    w.restore(saved)
    for _ in range(3):
        w.restart()
        assert run(w)["recovering"] and run(w)["recovery"] == 2
    made = w.request()
    w.submit(made)
    w.work(2)
    assert not w.rows("SELECT * FROM jobs")


def test_a_freeze_ends_only_after_a_complete_and_confirmed_comparison(world):
    w = world()
    saved = w.backup()
    w.health()
    w.restore(saved)
    w.parts.approval.always("claims", "silent")
    w.work()
    assert confirm(w)[0] == 422
    w.parts.approval.heal()
    w.work()
    assert confirm(w)[0] == 422, "no journal was compared"
    compare(w, "m1")
    assert confirm(w)[0] == 422
    compare(w, "m2")
    assert w.operator("confirm", machines={"m1": IN})[0] == 422
    assert confirm(w, m2=OUT)[0] == 422
    assert run(w)["recovering"]
    assert confirm(w)[0] == 200 and not run(w)["recovering"]
    assert confirm(w)[0] == 422
    job = w.job()
    w.holder(job).go()
    w.work(2)
    assert w.status(job)["state"] == "verified"


def test_nothing_starts_during_the_freeze(world):
    w = world()
    waiting = w.request()
    job, machine, entry = placed(w)
    w.parts.approval.always("claim", "silent")
    w.submit(waiting)
    saved = w.backup()
    w.health()
    w.parts.approval.heal()
    w.restore(saved)
    w.health()
    w.work(3)
    assert not w.attempts(waiting["envelope"]["job_id"])
    assert machine.redeem(entry)["do"] == "stop" and machine.next() is None
    fresh = w.request()
    status, said = w.submit(fresh)
    assert (status, said["class"], said["job"]) == (500, "unknown effect", fresh["envelope"]["job_id"])
    assert not w.rows("SELECT * FROM jobs WHERE job = %s", fresh["envelope"]["job_id"]) and job
    bad = w.request(agent="x")
    assert w.submit(bad)[0] == 422, "what a rule refuses stays refused"


@scenario("A permit from before a recovery expires")
def test_a_permit_from_before_a_recovery_expires(world):
    w = world()
    job, machine, _ = placed(w)
    w.operator("restored")
    w.wait(601)
    (attempt,) = w.attempts(job)
    assert attempt["state"] == "held" and len(w.places()) == 1
    w.work(3)
    assert len(w.attempts(job)) == 1 and machine


@scenario("A job from before a recovery is stopped")
@pytest.mark.parametrize("how", ["stop", "refusal"])
def test_a_stop_or_refusal_after_a_recovery_proves_nothing(world, how):
    w = world()
    job, machine, entry = placed(w)
    w.parts.factory.always("sign_out", "silent")
    machine.redeem(entry)
    w.operator("restored")
    if how == "stop":
        w.stop(job)
    else:
        w.parts.factory.heal()
        w.parts.factory.ended[job, 1] = 1
        w.work()
        assert w.attempts(job)[0]["signout"] == "refused"
    assert w.attempts(job)[0]["state"] == "held" and len(w.places()) == 1
    machine.close(entry)
    machine.report_end(entry)
    assert not w.places() and w.attempts(job)[0]["closed"] == "never started"


@scenario("The approval service knows a job that the database has lost", "A job is sent again during the freeze")
def test_a_job_that_only_a_claim_shows(world):
    w = world()
    saved = w.backup()
    made = w.request()
    w.submit(made)
    w.service.send()
    job = made["envelope"]["job_id"]
    w.restore(saved)
    status, said = w.submit(made)
    assert (status, said["class"], said["job"]) == (500, "unknown effect", job)
    assert not w.rows("SELECT * FROM jobs")
    w.work()
    (attempt,) = w.attempts(job)
    assert attempt["state"] == "held" and attempt["rebuilt"]
    compare(w)
    confirm(w)
    w.approve(made)
    assert w.submit(made | {"operation": "again"})[0] == 422
    w.work(3)
    assert len(w.attempts(job)) == 1 and not w.places()
    assert w.decide("attempt", job=job, number=1, again=True, reason="checked")[0] == 200
    assert w.submit(made | {"operation": "once-more"})[0] == 200
    w.work(2)
    assert [a["number"] for a in w.attempts(job)] == [1, 2]
    w.holder(job).go()
    w.work(3)
    assert w.status(job)["state"] == "verified" and w.observer.starts[job] == 1


@scenario("The database has lost a stop")
def test_a_lost_stop_does_not_let_a_job_go(world):
    w = world()
    w.operator("freeze")
    job = w.job()
    saved = w.backup()
    w.stop(job)
    recover(w, saved)
    w.operator("unfreeze")
    w.work(3)
    assert not w.attempts(job) and "right person" in w.status(job)["why"]
    assert w.decide("go_on", name="olga", job=job)[0] == 403
    assert w.decide("go_on", job=job)[0] == 200
    w.work()
    assert len(w.attempts(job)) == 1


@scenario("A machine has lost its journal")
def test_a_machine_without_a_journal(world):
    w = world()
    job, machine, entry = placed(w)
    machine.send_journal(lost=True)
    state = w.rows("SELECT * FROM machines WHERE machine = %s", machine.name)[0]
    assert state["out"] and run(w)["recovery"] == 1 and not run(w)["recovering"]
    assert machine.redeem(entry)["do"] == "stop" and machine.next() is None
    assert w.operator("back", machine=machine.name, nothing_runs=True, nothing_remains=True)[0] == 200
    said = machine.redeem(entry)
    assert said["do"] == "stop" and "journal" in said["reason"]
    machine.health()
    w.wait(601)
    w.health()
    w.work(2)
    assert w.attempts(job)[0]["closed"] == "never started" and len(w.attempts(job)) == 2


@scenario("A machine never answers the comparison")
def test_a_machine_that_is_gone_for_good(world):
    w = world()
    job, machine, _ = running(w)
    other = next(n for n in w.machines if n != machine.name)
    saved = w.backup()
    w.health()
    w.restore(saved)
    compare(w, other)
    assert confirm(w)[0] == 422
    assert w.operator("out", machine=machine.name, why="gone")[0] == 200
    assert confirm(w, **{machine.name: OUT})[0] == 200
    w.work(3)
    assert w.attempts(job)[0]["state"] == "held"
    said = w.decide("show", job=job)[1]
    assert said["journals_missing"] == [machine.name]
    # It comes back later: first its journal, or a check because the journal is lost.
    check = {"machine": machine.name, "nothing_runs": True, "nothing_remains": True}
    assert w.operator("back", **check)[0] == 422
    compare(w, machine.name)
    assert w.operator("back", **check)[0] == 200


@scenario("The database has lost that a machine was out of service")
def test_the_operator_confirms_the_state_of_each_machine(world):
    w = world()
    saved = w.backup()
    w.operator("out", machine="m2", why="broken disk")
    w.restore(saved)
    compare(w)
    assert confirm(w, m2=OUT)[0] == 422, "the records show it in service"
    assert run(w)["recovering"]
    w.operator("out", machine="m2", why="broken disk")
    assert confirm(w, m2=OUT)[0] == 200
    jobs = [w.job() for _ in range(3)]
    assert {a["machine"] for j in jobs for a in w.attempts(j)} == {"m1"}


@scenario("A result arrives during the freeze")
@pytest.mark.parametrize("first", ["m1", "m2"])
def test_a_result_during_the_freeze(world, first):
    w = world()
    job, machine, entry = running(w)
    saved = w.backup()
    w.health()
    w.restore(saved)
    compare(w, first)
    machine.work(entry)
    assert machine.report_result(entry)["result"] == "recorded"
    machine.report_end(entry)
    w.work(3)
    assert not w.status(job)["outcome"]["verified"] and not w.places()


@scenario("The database has lost a decision")
def test_a_result_after_a_lost_decision(world):
    w = world()
    job, machine, entry = running(w)
    w.wait(days=1)
    saved = w.backup()
    w.decide("attempt", job=job, number=1, again=False, reason="gone")
    recover(w, saved)
    machine.work(entry)
    machine.report_result(entry)
    machine.report_end(entry)
    w.work(3)
    assert w.status(job)["state"] == "held" and not w.status(job)["outcome"]["verified"]
    assert w.decide("go_on", job=job)[0] == 200
    w.work()
    assert w.status(job)["state"] == "verified"


def test_a_running_job_survives_a_recovery_without_losses(world):
    w = world()
    job, machine, entry = running(w)
    w.operator("restored")
    compare(w)
    assert not w.rows("SELECT * FROM listed") and w.attempts(job)[0]["state"] == "open"
    assert machine.health()["attempts"][0]["do"] == "go on"
    confirm(w)
    machine.work(entry)
    machine.report_result(entry)
    machine.report_end(entry)
    w.decide("go_on", job=job)
    w.work(2)
    assert w.status(job)["state"] == "verified"


def test_a_stop_for_a_lost_job_applies_after_the_comparison(world):
    w = world()
    saved = w.backup()
    job, machine, entry = released(w)
    w.restore(saved)
    mine, theirs = w.stop(job), w.stop(job, who="stranger")
    assert mine == theirs and mine[1]["class"] == "unknown effect" and mine[1]["job"] == job
    assert w.ask("caller", "status", {"job": job})[1]["class"] == "unknown effect"
    compare(w)
    said = w.status(job)
    assert said["stop"]["requested"] and not said["stop"]["confirmed"]
    assert w.events("stop requested", job)[0]["who"] == "app-1" and len(w.events("stop requested", job)) == 1
    machine.report_end(entry)
    assert w.attempts(job)[0]["state"] == "held", "a stop does not close it"


def test_a_first_receipt_is_still_given_in_the_freeze(world):
    w = world()
    made = w.request()
    first = w.submit(made)
    w.operator("restored")
    assert w.submit(made) == first


@scenario("A machine has lost its journal")
def test_a_journal_that_is_lost_in_a_recovery_is_shown_as_missing(world):
    """The job had already run there. Whoever lets it go on has to know what nobody can tell."""
    w = world()
    w.operator("freeze")
    job = w.job()
    w.operator("unfreeze")
    saved = w.backup()
    w.work()
    machine = w.holder(job)
    machine.go()
    w.work(3)
    w.restore(saved)
    machine.send_journal(lost=True)
    compare(w, *(n for n in w.machines if n != machine.name))
    assert confirm(w, **{machine.name: OUT})[0] == 200
    assert w.decide("show", job=job)[1]["journals_missing"] == [machine.name]
    w.operator("back", machine=machine.name, nothing_runs=True, nothing_remains=True, journal_lost=True)
    assert w.decide("show", job=job)[1]["journals_missing"] == [machine.name], "a check brings no journal back"
    w.work(3)
    assert len(w.attempts(job)) == 0 and w.observer.starts[job] == 1


def test_a_machine_that_the_old_database_did_not_know_has_to_be_confirmed(world):
    w = world(start=False)
    both = w.settings["machines"]
    w.start(machines=both[:1])
    w.machines["m1"].health()
    saved = w.backup()
    w.restart()
    w.health()
    w.server.restore(w.database, saved)     # under the running service
    assert w.machines["m1"].health()["class"] == "unknown effect"
    assert run(w)["recovering"]
    compare(w, "m1")
    assert w.operator("confirm", machines={"m1": IN})[0] == 422
    compare(w, "m2")
    assert confirm(w)[0] == 200


def test_a_sign_out_names_a_machine_that_nobody_knows(world):
    w = world()
    saved = w.backup()
    made = w.request()
    job = made["envelope"]["job_id"]
    w.approve(made)
    w.parts.approval.held[job] = {"job": job, "scope": "team-1", "digest": "x", "claimant": "omnigate"}
    w.parts.factory.out[job, 1] = {"job": job, "number": 1, "machine": "m9", "worker": "writer", "copy": 1}
    w.health()
    w.restore(saved)
    compare(w)
    assert confirm(w)[0] == 422, "somebody has to say what became of m9"
    assert w.operator("out", machine="m9", why="nobody knows it")[0] == 200
    states = {name: IN for name in w.machines} | {"m9": OUT}
    assert w.operator("confirm", machines=states)[0] == 200
    number = w.attempts(job)[0]["number"]
    assert w.decide("attempt", job=job, number=number, again=False, reason="gone")[0] == 200
    w.work(2)
    _, machine, entry = placed(w)
    assert machine.redeem(entry, machine.choose(entry, copy=1))["do"] == "choose again"
    checked = {"machine": "m9", "nothing_runs": True, "nothing_remains": True, "journal_lost": True}
    assert w.operator("back", **checked)[0] == 200
    assert machine.redeem(entry, machine.choose(entry, copy=1))["do"] == "ask again"


@pytest.mark.parametrize("known", [True, False])
def test_an_approval_that_lost_work_may_have_used_is_not_a_new_one(world, known):
    """The records lost the whole job, or only its second approval with the attempt under it."""
    w = world()
    saved = w.backup()
    if known:
        job, _, _ = lost(w)
        saved = w.backup()
        w.decide("attempt", job=job, number=1, again=True, reason="lost")
        w.approve(w.requests[job])
        assert w.submit(w.requests[job] | {"operation": "the-second"})[1]["new_approval"]
        w.health()
        w.work()
    else:
        job = w.job()
    w.holder(job).go(w.holder(job).take(job))
    w.work(3)
    starts = w.observer.starts[job]
    recover(w, saved)
    number = w.attempts(job)[-1]["number"]
    assert w.decide("attempt", job=job, number=number, again=True, reason="once more")[0] == 200
    status, said = w.submit(w.requests[job] | {"operation": "the-same-approval"})
    assert status == 200 and not said["new_approval"], said
    w.work(3)
    assert w.attempts(job)[-1]["number"] == number and w.observer.starts[job] == starts
    w.approve(w.requests[job])
    assert w.submit(w.requests[job] | {"operation": "a-new-approval"})[1]["new_approval"]
    w.work(2)
    assert w.attempts(job)[-1]["number"] > number


@pytest.mark.parametrize("known", [True, False])
def test_a_proof_between_the_journal_and_the_comparison_counts(world, known):
    w = world()
    saved = w.backup()
    job, machine, entry = placed(w)
    if known:
        saved = w.backup()
    machine.redeem(entry)
    w.work()
    machine.redeem(entry)
    machine.start(entry)
    w.restore(saved)
    w.parts.approval.always("claims", "silent")
    compare(w)
    machine.report_end(entry)
    w.parts.approval.heal()
    w.work()
    (found,) = w.rows("SELECT * FROM listed WHERE job = %s", job)
    assert found["proof"] == "ended" and not w.places()


def test_a_machine_that_was_checked_before_the_comparison_keeps_nothing(world):
    w = world()
    saved = w.backup()
    job, machine, entry = signed_out(w)
    w.restore(saved)
    machine.journal.clear()
    machine.send_journal(lost=True)
    checked = {"machine": machine.name, "nothing_runs": True, "nothing_remains": True, "journal_lost": True}
    assert w.operator("back", **checked)[0] == 200
    w.work()
    (found,) = w.rows("SELECT * FROM listed WHERE job = %s", job)
    assert (found["machine"], found["proof"], found["out"]) == (machine.name, "checked", True) and not w.places() and entry


def test_a_stop_in_the_freeze_is_not_confirmed_before_the_comparison(world):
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
    w.restore(saved)
    said = w.stop(job)[1]
    assert said["stop"]["requested"] and not said["stop"]["confirmed"]
    compare(w)
    assert confirm(w)[0] == 200
    w.work(2)
    assert not w.status(job)["stop"]["confirmed"] and "stopped" not in w.parts.approval.outcomes.get(job, [])
    assert w.decide("attempt", job=job, number=2, again=False, reason="stopped")[0] == 200
    assert not w.status(job)["stop"]["confirmed"], "its machine still works"
    machine.report_end(entry)
    assert w.status(job)["stop"]["confirmed"]


def test_a_waiting_job_that_is_stopped_in_the_freeze_ends_with_it(world):
    w = world()
    w.operator("freeze")
    job = w.job()
    w.operator("restored")
    assert w.stop(job)[1]["state"] == "waits"
    compare(w)
    confirm(w)
    said = w.status(job)
    assert said["state"] == "stopped" and said["stop"]["confirmed"]


def test_a_job_that_only_a_claim_shows_has_no_confirmed_stop(world):
    w = world()
    saved = w.backup()
    job, machine, entry = running(w)
    w.parts.factory.out.clear()
    machine.journal.clear()
    recover(w, saved)
    w.stop(job)
    assert w.decide("attempt", job=job, number=1, again=False, reason="unknown")[0] == 200
    assert not w.status(job)["stop"]["confirmed"] and entry


def test_a_job_that_was_stopped_in_the_freeze_does_not_come_again(world):
    """The comparison found no such job. The caller may have repeated its first request on its own."""
    w = world()
    made = w.request()
    job = made["envelope"]["job_id"]
    w.approve(made)
    w.operator("restored")
    assert w.submit(made)[1]["class"] == w.stop(job)[1]["class"] == "unknown effect"
    w.operator("out", machine="m2", why="silent")
    compare(w, "m1")
    assert confirm(w, m2=OUT)[0] == 200
    for operation in (made["operation"], "after-the-freeze"):
        status, said = w.submit(made | {"operation": operation})
        assert (status, said["class"]) == (422, "refused") and "stopped" in said["reason"]
    w.work(2)
    assert not w.rows("SELECT * FROM jobs") and not w.places()


def test_the_report_of_a_lost_attempt_frees_no_copy_of_another_one(world):
    """Attempt 1 on one machine is known, and a late journal shows an attempt 1 on another one."""
    w = world()
    job, machine, entry = running(w)
    other = next(m for m in w.machines.values() if m is not machine)
    w.operator("restored")
    w.operator("out", machine=other.name, why="silent")
    compare(w, machine.name)
    assert confirm(w, **{other.name: OUT})[0] == 200
    other.journal[job, 1] = other.entry(job, 1, "alpha", "text-worker") | {
        "choice": {"worker": "writer", "copy": 4}, "steps": ["choice accepted", "input received"],
    }
    other.send_journal()
    w.work()
    assert [(row["machine"], row["copy"]) for row in w.rows("SELECT * FROM listed")] == [(other.name, 4)]
    real = w.parts.factory.report_end
    w.parts.factory.report_end = lambda body: {"confirmed": False} if body["machine"] == machine.name else real(body)
    assert w.decide("attempt", job=job, number=1, again=False, reason="two of them")[0] == 200
    machine.report_end(entry)
    w.work(3)
    (taken,) = w.rows("SELECT * FROM taken")
    assert not taken["reported"] and taken["freed"] is None


def test_a_job_that_came_back_is_offered_when_a_lost_attempt_frees_its_copy(world):
    w = world({"machines": {"m1": {"kind": "linux", "slots": 5, "rings": ["alpha"], "copies": [("writer", 1)]}}})
    saved = w.backup()
    gone, machine, entry = running(w)
    recover(w, saved)
    w.decide("attempt", job=gone, number=2, again=False, reason="gone")
    w.work(2)
    machine.copies = [*machine.copies, dict(machine.copies[0], copy=2)]
    w.parts.enrollment.bindings["writer", 2] = {"machine": "m1", "revision": 1, "current": True}
    machine.health()
    job, _, other = placed(w)
    machine.give_back(other)
    w.work(2)
    assert len(w.attempts(job)) == 1
    machine.report_end(entry)
    w.work(2)
    assert len(w.attempts(job)) == 2


def test_a_restore_under_an_idle_service_is_noticed_by_the_next_question(world):
    w = world()
    saved = w.backup()
    job, _, _ = running(w)
    w.server.restore(w.database, saved)
    status, said = w.ask("caller", "status", {"job": job})
    assert (status, said["class"], said["job"]) == (500, "unknown effect", job)
    assert run(w)["recovering"] and w.ask("caller", "status", {"job": job})[1]["class"] == "unknown effect"


def test_another_restore_while_the_parts_are_asked(world):
    """What was asked before the second restore says nothing about the records after it."""
    w = world()
    saved = w.backup()
    job, machine, entry = running(w)
    machine.work(entry)
    machine.report_result(entry)
    machine.report_end(entry)
    w.work(3)
    other = next(m for m in w.machines.values() if m is not machine)
    w.operator("restored")
    w.operator("out", machine=other.name, why="silent")
    compare(w, machine.name)
    assert confirm(w, **{other.name: OUT})[0] == 200
    other.send_journal()
    real = w.parts.approval.claims

    def claims(body):
        w.parts.approval.claims = real
        said = real(body)
        w.server.restore(w.database, saved)
        w.status(job)       # any question notices it
        return said

    w.parts.approval.claims = claims
    w.work()
    assert run(w)["recovery"] == 3 and run(w)["recovering"]
    assert not [e for e in w.events("claims and sign-outs compared") if e["change"] < run(w)["recovered"]]
    for name in w.machines:
        w.operator("out", machine=name, why="new")
    w.work()
    assert confirm(w, m1=OUT, m2=OUT)[0] == 200
    assert [a["rebuilt"] for a in w.attempts(job)] == [True], "the claim shows the job"
    for m in w.machines.values():
        assert w.operator("back", machine=m.name, nothing_runs=True, nothing_remains=True, journal_lost=True)[0] == 200
    w.health()
    w.submit(w.requests[job] | {"operation": "again"})
    w.work(3)
    assert w.observer.starts[job] == 1 and len(w.attempts(job)) == 1


def test_a_stop_of_a_rebuilt_job_waits_for_every_journal(world):
    w = world()
    saved = w.backup()
    job, first, entry = placed(w)
    first.give_back(entry)
    w.work(2)
    second = w.holder(job)
    entry = second.take(job)
    second.redeem(entry)
    w.work()
    assert second is not first and second.redeem(entry)["do"] == "start"
    second.start(entry)
    w.wait(days=1)
    first.health()
    assert w.decide("attempt", job=job, number=2, again=False, reason="it is cut off")[0] == 200
    w.work(3)
    w.restore(saved)
    compare(w, first.name)
    w.operator("out", machine=second.name, why="silent")
    assert confirm(w, **{second.name: OUT})[0] == 200
    w.stop(job)
    number = w.attempts(job)[-1]["number"]
    w.decide("attempt", job=job, number=number, again=False, reason="stopped")
    assert not w.status(job)["stop"]["confirmed"], "its journal would show the work that still runs"
    second.send_journal()
    w.work(2)
    assert not w.status(job)["stop"]["confirmed"]
    second.report_end(entry)
    assert w.status(job)["stop"]["confirmed"]


def test_one_unusable_approval_does_not_hold_the_others(world):
    w = world()
    good, bad = w.job(), w.job()
    w.parts.approval.jobs[bad]["expires"] = "soon"
    w.operator("restored")
    compare(w)
    assert confirm(w)[0] == 200
    w.work(3)
    waiting = w.operator("look")[1]["unconfirmed"]
    assert [(m["call"], m["key"]) for m in waiting] == [("approval", f"{bad}:2")] and good


def test_no_approval_is_new_before_the_old_one_is_known(world):
    w = world()
    job, machine, _ = lost(w)
    machine.health()
    real = w.parts.approval.approval
    w.parts.approval.approval = lambda body: {"approval": "?"} if "key" in body else real(body)
    recover(w)
    number = w.attempts(job)[-1]["number"]
    assert w.decide("attempt", job=job, number=number, again=True, reason="again")[0] == 200
    w.approve(w.requests[job])
    again = w.requests[job] | {"operation": "the-next-one"}
    status, said = w.submit(again)
    assert (status, said["class"]) == (503, "no effect, send again") and "at the recovery" in said["reason"]
    w.parts.approval.approval = real
    w.work()
    status, said = w.submit(again)
    assert status == 200 and not said["new_approval"], "nobody can tell whether lost work had used it"
    w.approve(w.requests[job])
    assert w.submit(again | {"operation": "one-more"})[1]["new_approval"]


def test_a_refused_question_does_not_make_a_used_approval_new(world):
    """The approval service refuses for a reason of its own. That does not mean that the job has none."""
    w = world()
    job, _, _ = lost(w)
    saved = w.backup()
    w.decide("attempt", job=job, number=1, again=True, reason="lost")
    w.approve(w.requests[job])
    assert w.submit(w.requests[job] | {"operation": "the-second"})[1]["new_approval"]
    w.health()
    w.work()
    w.holder(job).go(w.holder(job).take(job))
    w.work(3)
    starts = w.observer.starts[job]
    w.parts.approval.always("approval", "refuse")
    recover(w, saved)
    w.work(2)
    assert [(m["call"], m["key"]) for m in w.operator("look")[1]["unconfirmed"]] == [("approval", f"{job}:2")]
    w.parts.approval.heal()
    number = w.attempts(job)[-1]["number"]
    assert w.decide("attempt", job=job, number=number, again=True, reason="once more")[0] == 200
    again = w.requests[job] | {"operation": "the-same-approval"}
    status, said = w.submit(again)
    assert (status, said["class"]) == (503, "no effect, send again") and "at the recovery" in said["reason"]
    w.work()
    status, said = w.submit(again)
    assert status == 200 and not said["new_approval"], said
    w.health()
    w.work(3)
    assert w.attempts(job)[-1]["number"] == number and w.observer.starts[job] == starts


def test_a_refused_question_is_asked_again_and_holds_no_other_job(world):
    def waiting():
        return [m["key"] for m in w.operator("look")[1]["unconfirmed"] if m["call"] == "approval"]

    w = world()
    w.job(), w.job()
    w.parts.approval.fail("approval", "refuse")
    w.operator("restored")
    compare(w)
    assert len(waiting()) == 1
    w.work()
    assert not waiting() and len(w.rows("SELECT * FROM approvals")) == 2


@pytest.mark.parametrize("ended", [True, False])
def test_a_later_journal_does_not_use_up_a_new_approval(world, ended):
    w = world()
    job, machine, _ = lost(w)
    other = next(m for m in w.machines.values() if m is not machine)
    machine.health()
    w.operator("restored")
    first, later = (other, machine) if ended else (machine, other)
    if ended:
        w.operator("out", machine=later.name, why="silent")
    compare(w, first.name)
    if ended:
        assert confirm(w, **{later.name: OUT})[0] == 200
    assert w.decide("attempt", job=job, number=1, again=True, reason="again")[0] == 200
    w.approve(w.requests[job])
    compare(w, later.name)
    if not ended:
        assert confirm(w)[0] == 200
        w.decide("go_on", job=job)
    assert w.submit(w.requests[job] | {"operation": "the-second"})[1]["new_approval"]
    w.health()
    w.work(2)
    assert len(w.attempts(job)) == 2


def test_a_job_without_an_approval_waits_for_no_answer(world):
    w = world()
    job, machine, _ = lost(w)
    machine.health()
    w.parts.approval.jobs.pop(job)
    recover(w)
    w.work()
    assert not w.operator("look")[1]["unconfirmed"] and not w.rows("SELECT * FROM approvals WHERE added = 0")
    w.approve(w.requests[job])
    number = w.attempts(job)[-1]["number"]
    assert w.decide("attempt", job=job, number=number, again=True, reason="again")[0] == 200
    assert w.submit(w.requests[job] | {"operation": "the-first-one-since"})[1]["new_approval"]


def test_a_proof_after_the_check_still_confirms_a_stop(world):
    w = world()
    saved = w.backup()
    job, machine, entry = running(w)
    w.restore(saved)
    compare(w)
    w.operator("out", machine=machine.name, why="a check")
    assert w.operator("back", machine=machine.name, nothing_runs=True, nothing_remains=True)[0] == 200
    assert confirm(w)[0] == 200
    w.stop(job)
    assert w.decide("attempt", job=job, number=2, again=False, reason="stopped")[0] == 200
    assert not w.status(job)["stop"]["confirmed"], "only the machine itself shows it"
    machine.report_end(entry)
    assert w.status(job)["stop"]["confirmed"]


def test_a_journal_that_is_lost_after_the_comparison_hides_nothing(world):
    w = world()
    job, machine, entry = running(w)
    other = next(m for m in w.machines.values() if m is not machine)
    recover(w)
    w.decide("go_on", job=job)
    other.send_journal(lost=True)
    w.operator("back", machine=other.name, nothing_runs=True, nothing_remains=True, journal_lost=True)
    assert w.decide("show", job=job)[1]["journals_missing"] == []
    w.stop(job)
    machine.report_end(entry)
    assert w.status(job)["stop"]["confirmed"]


def test_a_lost_journal_without_a_recovery_keeps_no_later_proofs(world):
    w = world()
    machine = w.machines["m1"]
    w.operator("out", machine="m2", why="not needed")
    machine.send_journal(lost=True)
    assert w.operator("back", machine="m1", nothing_runs=True, nothing_remains=True)[0] == 200
    machine.health()
    for _ in range(2):
        w.job()
        machine.go()
        w.work(2)
    assert "proofs" not in w.rows("SELECT journal FROM machines WHERE machine = 'm1'")[0]["journal"]
