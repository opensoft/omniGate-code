"""At each contact a machine hears whether to go on."""

from threading import Thread

import pytest

from omnigate.service import contact
from omnigate.service.identity import signed
from testkit.machine import Lost
from testkit.steps import lost, running, signed_out

scenario = pytest.mark.scenario


def told(machine, job, number=1):
    said = machine.health()
    return next(a for a in said["attempts"] if (a["job"], a["number"]) == (job, number))


ENDS = {
    "approval": lambda w, job, m: w.parts.approval.jobs[job].update(current=False),
    "lease": lambda w, job, m: w.parts.enrollment.leases[m].update(current=False),
    "membership": lambda w, job, m: w.parts.rings.machines[m]["memberships"].clear(),
    "selection": lambda w, job, m: w.parts.rings.machines[m]["plan"].update(selected={}),
    "consent": lambda w, job, m: w.parts.rings.machines[m].update(consent=None),
    "binding": lambda w, job, m: [b.update(current=False) for b in w.parts.enrollment.bindings.values()],
    "stop": lambda w, job, m: w.stop(job),
}


@scenario("The approval is withdrawn during the work")
@pytest.mark.parametrize("name", ENDS)
def test_authority_ends_during_the_work(world, name):
    w = world()
    job, machine, entry = running(w)
    assert told(machine, job)["do"] == "go on"
    ENDS[name](w, job, machine.name)
    assert told(machine, job)["do"] == "stop"
    assert len(w.places()) == 1 and w.events("told to stop", job)
    answers = w.observer.counts()["answers_with_input"]
    machine.redeem(entry)
    assert w.observer.counts()["answers_with_input"] == answers
    machine.report_end(entry)
    assert not w.places()


def test_a_silent_part_does_not_let_work_go_on(world):
    w = world()
    job, machine, _ = running(w)
    w.parts.approval.always("approval", "silent")
    assert told(machine, job)["do"] == "stop"


def test_the_owners_hours_are_no_question_of_authority(world):
    """The ring rules only ask a new job to wait outside these hours."""
    w = world()
    job, machine, _ = running(w)
    w.parts.rings.machines[machine.name]["plan"]["window"] = [0, 60]
    assert told(machine, job)["do"] == "go on"


@scenario("The factory does not confirm the sign-out again")
@pytest.mark.parametrize("how", ["silent", "not current"])
def test_a_new_signed_copy_needs_the_factory(world, how):
    w = world()
    job, machine, entry = running(w)
    first = entry["input"]["worker_record"]
    assert signed(w.service.public, first["body"], first["signature"])
    w.clock.pass_(1000)
    assert "worker_record" not in told(machine, job), "the first copy still has most of its time"
    w.clock.pass_(1000)
    if how == "silent":
        w.parts.factory.always("confirm", "silent")
    else:
        w.parts.factory.out.clear()
    assert "worker_record" not in told(machine, job)
    if how == "silent":
        w.parts.factory.heal()
        new = told(machine, job)["worker_record"]
        assert signed(w.service.public, new["body"], new["signature"])
        assert new["body"]["until"] > first["body"]["until"]


@scenario("The answer with the new copy is lost")
def test_a_lost_answer_with_a_new_copy_ends_no_healthy_job(world):
    w = world()
    job, machine, entry = running(w)
    limit = w.service.settings.limits["offline_minutes"] * 60
    first = entry["until"]
    w.clock.pass_(limit // 2 + 1)
    machine.lose = ["health"]
    with pytest.raises(Lost) as gone:
        machine.health()
    assert gone.value.answer[1]["attempts"][0]["worker_record"]["body"]["until"] > first
    assert entry["until"] == first, "the machine still has the old copy"
    w.clock.pass_(60)
    assert "worker_record" in told(machine, job) and entry["until"] > first
    assert "worker_record" not in told(machine, job), "now it has a fresh one"
    w.clock.pass_(limit // 2 - 120)
    assert w.clock.now() > first or entry["until"] > w.clock.now()
    assert told(machine, job)["do"] == "go on"


def test_a_machine_without_any_copy_gets_one(world):
    w = world()
    job, machine, entry = running(w)
    entry["until"] = None
    assert "worker_record" in told(machine, job)


def test_every_answer_can_bring_a_new_copy(world):
    """Between two health reports, the service goes by what it has sent."""
    w = world()
    job, machine, entry = running(w)
    first = entry["until"]
    w.clock.pass_(w.service.settings.limits["offline_minutes"] * 30 + 1)
    machine.next()
    assert entry["until"] > first and job


@scenario("A machine still works on a closed attempt")
def test_work_on_a_closed_attempt_is_told_to_stop(world):
    w = world()
    job, machine, entry = lost(w)
    w.decide("attempt", job=job, number=1, again=False, reason="lost")
    assert told(machine, job)["do"] == "stop"
    assert len(w.places()) == 1
    machine.report_end(entry)
    assert not w.places()


def test_work_that_nobody_knows_is_told_to_stop(world):
    w = world()
    machine = w.machines["m1"]
    entry = machine.entry("job-unknown", 3)
    entry["state"] = "running"
    assert told(machine, "job-unknown", 3)["do"] == "stop"


@scenario("A lost machine comes back")
def test_a_machine_out_of_service_makes_contact(world):
    w = world()
    job, machine, entry = running(w)
    w.operator("out", machine=machine.name, why="lost")
    assert not w.places()
    said = machine.health()
    assert said["out_of_service"] and said["attempts"][0]["do"] == "stop"
    assert w.rows("SELECT report FROM machines WHERE machine = %s", machine.name)[0]["report"]["at"] == w.clock.now()
    assert machine.next() is None and machine.redeem(entry)["do"] == "stop"
    other = w.job()
    assert w.attempts(other)[0]["machine"] != machine.name
    assert w.operator("back", machine=machine.name, nothing_runs=True, nothing_remains=False)[0] == 422
    assert w.operator("back", machine=machine.name, nothing_runs=False, nothing_remains=True)[0] == 422
    assert w.operator("back", machine=machine.name, nothing_runs=True, nothing_remains=True)[0] == 200
    machine.journal.clear()
    machine.health()
    third, fourth = w.job(), w.job()
    assert machine.name in {w.attempts(j)[0]["machine"] for j in (third, fourth)}
    assert w.attempts(job)[0]["state"] == "held"


@pytest.mark.parametrize("action", ["pause", "stop"])
@pytest.mark.parametrize("withdrawn", [True, False])
def test_the_owners_pause_does_not_hide_that_authority_has_ended(world, action, withdrawn):
    w = world()
    job, machine, _ = running(w)
    w.parts.rings.machines[machine.name]["controls"]["alpha"] = {"action": action, "until": "2026-01-06T00:00:00Z"}
    if withdrawn:
        w.parts.rings.unreleased.add(job)
    assert told(machine, job)["do"] == ("go on" if action == "pause" and not withdrawn else "stop")


def test_every_contact_tells_a_machine_whether_to_go_on(world):
    w = world()
    job, machine, entry = running(w)
    spot = {"job": job, "number": 1}

    def heard(operation, body):
        status, said = machine.call(operation, body)
        assert status in (200, 422)
        return [(a["job"], a["do"]) for a in said.get("attempts", [])]

    result = machine.work(entry)
    wrong = result | {"attempt": {"job": "job-other", "number": 1}}
    contacts = [("started", spot), ("next", {}), ("result", wrong), ("journal", {"entries": []}), ("permit", spot)]
    assert [heard(*one) for one in contacts] == [[(job, "go on")]] * len(contacts)
    w.stop(job)
    assert [heard(*one) for one in contacts] == [[(job, "stop")]] * len(contacts)
    machine.report_end(entry)
    assert heard("next", {}) == [] and heard("started", spot) == [(job, "stop")]


def test_a_health_report_from_the_future_does_not_stay(world):
    w = world()
    m1, m2 = w.machines["m1"], w.machines["m2"]
    own = list(m2.copies)
    early = m2.report | {"at": "2099-01-01T00:00:00Z", "copies": [*own, m1.copies[0]]}
    assert m2.call("health", {"report": early, "attempts": []})[0] == 200
    assert w.events("health report from the future")[0]["machine"] == "m2"
    m2.health()
    (row,) = w.rows("SELECT * FROM machines WHERE machine = 'm2'")
    assert row["report"]["at"] == w.clock.now() and row["report"]["copies"] == own


@pytest.mark.parametrize("end", ["worker", "sign-out"])
def test_a_repeated_redemption_gets_one_order(world, end):
    w = world()
    job, machine, entry = signed_out(w)
    assert machine.redeem(entry)["do"] == "start"
    if end == "worker":
        w.parts.factory.workers["writer"]["approved"] = False
    else:
        w.parts.factory.out.clear()
    said = machine.redeem(entry)
    assert said["do"] == "stop" and job not in [a["job"] for a in said.get("attempts", [])]


@pytest.mark.parametrize("first", ["this answer", "another request"])
def test_a_restore_before_the_last_look_lets_no_input_leave(world, monkeypatch, first):
    """The redemption is stored and its answer is ready. Then a restore comes, and one of the two notices it first."""
    w = world()
    job, machine, entry = signed_out(w)
    saved = w.backup()
    real = contact.standing

    def standing(*args):
        monkeypatch.setattr(contact, "standing", real)
        assert w.rows("SELECT * FROM redemptions"), "without the restore, the input would leave now"
        w.server.restore(w.database, saved)
        if first == "another request":
            other = Thread(target=w.status, args=[job])
            other.start()
            other.join()
            assert w.rows("SELECT recovering FROM run")[0]["recovering"]
        return real(*args)

    monkeypatch.setattr(contact, "standing", standing)
    said = machine.redeem(entry)
    assert said["class"] == "unknown effect" and "inputs" not in said and not w.observer.releases, said
    assert w.rows("SELECT recovery, recovering FROM run") == [{"recovery": 2, "recovering": True}]
    said = machine.redeem(entry)
    assert said["do"] == "stop" and "before a recovery" in said["reason"]


@pytest.mark.parametrize("change", [{"job": ["x"]}, {"attempt": {}}, {"job": None}])
def test_a_forged_permit_does_not_hide_the_other_orders(world, change):
    w = world()
    job, machine, entry = running(w)
    permit = entry["permit"] | {"body": entry["permit"]["body"] | change}
    status, said = machine.call(
        "redeem", {"permit": permit, "proof": machine.proof(entry["permit"], "n-1"), "nonce": "n-1", "choice": entry["choice"]}
    )
    assert status == 403 and [(a["job"], a["do"]) for a in said["attempts"]] == [(job, "go on")]
