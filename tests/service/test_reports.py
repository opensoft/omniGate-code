"""What a machine is sent is enough for everything that it has to report, and nothing gets lost."""

import re

import pytest

from testkit.steps import placed, released, running, signed_out

from .test_choice import ready
from .test_recovery import recover

scenario = pytest.mark.scenario


def attempt(w, job):
    return w.attempts(job)[-1]


def freed(w, job):
    return len(w.events("place released", job))


def shown(w, job):
    """What the person who decides sees of the last attempt."""
    return w.decide("show", job=job)[1]["attempts"][-1]


@scenario("A machine knows only what it was sent")
def test_a_machine_can_name_everything_that_is_compared(world):
    w = world()
    job, machine, entry = released(w)
    record = w.requests[job]["record"]
    assert (entry["input"]["source"], entry["input"]["evidence"]) == (record["source"], record["evidence"])
    # From here on, the machine has nothing but its set-up file, its permit and these answers.
    assert not [name for name, held in vars(machine).items() if held in (w, w.parts, w.requests)]
    machine.start(entry)
    machine.report_start(entry)
    machine.work(entry)
    assert machine.report_result(entry)["result"] == "waiting"
    assert machine.report_end(entry)["proof"] is True
    w.work()
    assert w.status(job)["state"] == "verified"


@scenario("A command fails without an output")
def test_a_failed_command_without_an_output(world):
    w = world()
    job, machine, entry = running(w)
    machine.work(entry, exit=9)
    del entry["result"]["output"]
    entry["result"]["failed"] = "it wrote more than 1 MiB"
    assert machine.report_result(entry)["result"] == "refused"
    machine.report_end(entry)
    w.work(3)
    (row,) = w.rows("SELECT * FROM results WHERE job = %s", job)
    assert row["reason"] == "the command failed and gave no output" and "output" not in row["body"]
    assert w.decide("show", job=job)[1]["results"][0]["body"]["failed"] == "it wrote more than 1 MiB"
    assert attempt(w, job)["state"] == "held" and freed(w, job) == 1
    assert not w.status(job)["outcome"]["verified"] and w.parts.domain.calls["check"] == 0
    (seen,) = w.ask("caller", "evidence", {"job": job})[1]["results"]
    assert (seen["failed"], seen["output"]) == (True, None) and "1 MiB" not in repr(seen)


def test_a_failed_command_with_an_output_goes_to_the_domain(world):
    w = world()
    job, machine, entry = running(w)
    machine.work(entry, exit=3, failed="exit code 3")
    w.parts.domain.answer = "confirmed"
    assert machine.report_result(entry)["result"] == "waiting"
    machine.report_end(entry)
    w.work()
    assert w.status(job)["state"] == "verified" and w.status(job)["outcome"]["exit"] == 3


def test_a_result_without_an_output_has_to_say_why(world):
    w = world()
    job, machine, entry = running(w)
    machine.work(entry)
    del entry["result"]["output"]
    status, said = machine.call("result", entry["result"])
    assert status == 422 and not w.rows("SELECT * FROM results WHERE job = %s", job) and said["class"] == "refused"


USED = {"seconds": 1800, "cpu_ms": 12, "peak_memory": 4096}


@scenario("A time limit ended the work")
def test_a_time_limit_is_kept_and_shown(world):
    w = world()
    job, machine, entry = running(w)
    entry["state"] = "ended"
    proof = machine.ended(ended_by="the run deadline", command="ran", used=USED)
    assert machine.report_end(entry, proof)["proof"] is True
    w.work(3)
    row = attempt(w, job)
    assert (row["state"], freed(w, job), len(w.attempts(job))) == ("held", 1, 1)
    assert row["ending"] == {"ended_by": "the run deadline", "command": "ran", "used": USED}
    looked = w.operator("look")[1]
    assert [e["ending"]["ended_by"] for e in looked["endings"] if e["job"] == job] == ["the run deadline"]
    assert not w.status(job)["outcome"]["verified"]
    assert w.decide("attempt", job=job, number=1, again=True, reason="it was too slow")[0] == 200
    w.work(3)
    assert len(w.attempts(job)) == 1, "a new approval is still missing"
    w.approve(w.requests[job])
    w.submit(w.requests[job] | {"operation": "op-again"})
    w.health()
    w.work()
    assert len(w.attempts(job)) == 2


@scenario("The command may have run")
def test_the_person_who_decides_sees_that_the_command_may_have_run(world):
    w = world()
    job, machine, entry = released(w)
    machine.ask(entry)
    entry["state"] = "ended"
    machine.report_end(entry, machine.ended(ended_by="the machine started again", command="may have run"))
    w.work()
    assert attempt(w, job)["state"] == "held" and freed(w, job) == 1
    seen = shown(w, job)
    assert seen["ending"]["command"] == "may have run" and seen["may_have_started"]
    assert w.decide("attempt", job=job, number=1, again=False, reason="nobody knows")[0] == 200
    (event,) = w.events("attempt settled", job) or w.events("decision", job)
    assert event["body"]["ending"]["command"] == "may have run"


def test_the_first_words_about_the_end_stay(world):
    w = world()
    job, machine, entry = running(w)
    machine.report_end(entry, machine.ended(command="may have run"))
    machine.report_end(entry, machine.ended(command="did not run"))
    assert attempt(w, job)["ending"] == {"command": "may have run"}


def test_a_proof_is_no_outcome(world):
    w = world()
    job, machine, entry = running(w)
    machine.report_end(entry, machine.ended(command="ran", used=USED))
    w.work(3)
    outcome = w.status(job)["outcome"]
    assert (outcome["verified"], outcome["exit"], outcome["recorded"]) == (False, None, False)


@scenario("A proof comes too early")
def test_a_proof_before_the_comparison_can_count_later(world):
    w = world()
    saved = w.backup()
    job, machine, entry = running(w)
    w.parts.approval.always("claims", "silent")
    w.restore(saved)
    assert machine.health()["send"] == "journal"
    machine.send_journal()
    w.work()
    assert not w.attempts(job)
    proof = machine.close(entry)
    said = machine.report_end(entry, proof)
    assert (said["class"], said["proof"], said.get("later")) == ("accepted", False, True)
    w.parts.approval.heal()
    w.work(2)
    said = machine.report_end(entry, proof)
    assert said["proof"] is True and "later" not in said


def test_a_proof_that_can_never_count_says_so(world):
    w = world()
    machine = w.machines["m1"]
    entry = machine.entry("job-unknown", 1)
    said = machine.report_end(entry, machine.ended())
    assert (said["proof"], said["later"]) == (False, False)


def test_a_proof_with_a_result_says_whether_it_counts(world):
    w = world()
    job, machine, entry = running(w)
    machine.work(entry)
    assert machine.report_result(entry, proof=machine.close(entry))["proof"] is True
    assert freed(w, job) == 1


def test_a_returned_permit_says_whether_the_proof_counts(world):
    w = world()
    _, machine, entry = placed(w)
    assert machine.give_back(entry)[1]["proof"] is True
    _, machine, entry = released(w)
    status, said = machine.give_back(entry, proof=machine.never())
    assert status == 422 and (said["proof"], said["later"]) == (False, False)


def test_a_returned_permit_that_nobody_knows_yet(world):
    w = world()
    saved = w.backup()
    _, machine, entry = placed(w)
    w.parts.approval.always("claims", "silent")
    w.restore(saved)
    machine.health()
    status, said = machine.give_back(entry)
    assert status == 403 and (said["proof"], said["later"]) == (False, True)


@scenario("A machine is not fit")
def test_a_machine_that_is_not_fit_gets_no_new_job(world):
    w = world()
    job, machine, entry = running(w)
    said = machine.health(not_fit="Linux does not answer")
    assert [a["do"] for a in said["attempts"]] == ["go on"]
    (row,) = [m for m in w.operator("look")[1]["machines"] if m["machine"] == machine.name]
    assert "Linux does not answer" in repr(row)
    others = [w.attempts(w.job())[0]["machine"] for _ in range(2)]
    assert machine.name not in others
    waiting = w.job()
    assert not w.attempts(waiting)
    machine.health()
    w.work()
    assert w.attempts(waiting)[0]["machine"] == machine.name
    machine.work(entry)
    machine.report_result(entry)
    machine.report_end(entry)
    w.work()
    assert w.status(job)["state"] == "verified"


def test_a_refused_choice_says_whether_the_choice_was_the_cause(world):
    w = world()
    _, machine, entry = ready(w)
    wrong = machine.choose(entry) | {"copy": 77}
    said = machine.redeem(entry, wrong, nonce="n-1")
    assert (said["do"], said["choice_at_fault"]) == ("choose again", True)
    assert machine.redeem(entry, wrong, nonce="n-1")["choice_at_fault"] is True, "a repeat says the same"
    w.parts.evidence.always("machine", "silent")
    said = machine.redeem(entry, nonce="n-2")
    assert (said["do"], said["choice_at_fault"]) == ("choose again", False)
    w.parts.evidence.heal()
    assert machine.redeem(entry)["do"] == "ask again"


def test_every_answer_to_a_machine_carries_the_time(world):
    w = world()
    job, machine, entry = signed_out(w)
    form = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z")
    seen = []
    real = machine.send

    def send(operation, body):
        status, said = real(operation, body)
        seen.append((operation, status))
        assert form.fullmatch(said["time"]) and said["time"][:19] == w.clock.now()[:19], (operation, status)
        return status, said

    machine.send = send
    machine.go(entry)
    machine.next()
    machine.send_journal()
    machine.call("permit", {"job": "job-unknown", "number": 1})
    machine.call("nothing", {})
    machine.tell("next", {}, machine.marks[0], machine.marks[0])
    machine.lose_journal()
    assert {s for _, s in seen} >= {200, 409, 422}
    assert w.ask("host", "next", {}, w.people["caller"])[1]["time"]
    assert "time" not in w.status(job)


def test_the_time_is_exact_with_the_real_clock(combination):
    w = combination()
    times = {w.machines["m1"].health()["time"][20:23] for _ in range(6)}
    assert times != {"000"}


def test_a_journal_mark_counts_also_when_the_clock_is_silent(world, monkeypatch):
    from omnigate.service.ports import Silent

    w = world()
    machine = w.machines["m1"]

    def silent():
        raise Silent("no time")

    monkeypatch.setattr(w.clock, "exact", silent, raising=False)
    said = machine.health()
    assert said["class"] == "accepted" and "time" not in said


def test_the_ending_of_a_lost_attempt_is_kept_too(world):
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
    machine.report_end(entry, machine.ended(command="ran", ended_by="its own end"))
    seen = w.decide("show", job=job)[1]
    assert "its own end" in repr(seen)


def test_every_refusal_of_a_choice_says_whether_the_choice_was_the_cause(world):
    w = world()
    _, machine, entry = ready(w)
    for n in range(w.service.settings.limits["choices"]):
        assert machine.redeem(entry, machine.choose(entry) | {"copy": 70 + n}, nonce=f"n-{n}")["choice_at_fault"] is True
    said = machine.redeem(entry, machine.choose(entry), nonce="n-last")
    assert (said["do"], said["choice_at_fault"]) == ("stop", False) and "no choice is left" in said["reason"]
    job, machine, entry = ready(w)
    with w.service.store.change() as tx:
        tx.conn.execute("UPDATE reservations SET released = %s, how = 'a test' WHERE job = %s", [tx.number, job])
    said = machine.redeem(entry, machine.choose(entry), nonce="n-place")
    assert (said["do"], said["choice_at_fault"]) == ("stop", False) and "no longer stands" in said["reason"]


def test_the_answer_to_a_journal_says_that_its_proofs_can_count_later(world):
    w = world()
    saved = w.backup()
    job, machine, entry = running(w)
    machine.close(entry)
    w.restore(saved)
    machine.health()
    for _ in range(2):      # it is repeated while its answer may be lost
        said = machine.send_journal()
        assert (said["proof"], said["later"]) == (False, True)
    w.work(2)
    assert "proof" not in machine.send_journal(), "nothing is compared any more, so nobody has to wait for it"


def test_a_journal_that_nobody_asked_for_promises_nothing_about_its_proofs(world):
    w = world()
    job, machine, entry = running(w)
    machine.close(entry)
    said = machine.send_journal()
    assert said["class"] == "accepted" and not {"proof", "later"} & set(said)
    assert machine.report_end(entry)["proof"] is True


@scenario("A command fails without an output")
def test_an_operator_sees_why_a_command_failed(world):
    w = world()
    job, machine, entry = running(w)
    machine.work(entry, exit=9)
    entry["result"].pop("output")
    entry["result"]["failed"] = "it wrote more than 1 MiB"
    machine.report_result(entry)
    looked = w.operator("look")[1]
    (seen,) = [r for r in looked["failed"] if r["job"] == job]
    assert (seen["why"], seen["state"], seen["machine"], seen["number"]) == ("it wrote more than 1 MiB", "refused", machine.name, 1)
    assert "output" not in seen and "inputs" not in repr(seen)
