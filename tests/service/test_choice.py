"""The machine side chooses the worker, and the service checks the choice."""

from threading import Thread

import pytest
from psycopg.errors import IntegrityError

from omnigate.service.identity import sign
from testkit.world import executor
from testkit.steps import placed

scenario = pytest.mark.scenario
THREE = {"machines": {"m1": {"kind": "linux", "slots": 3, "rings": ["alpha"], "copies": [("writer", 1), ("writer", 2), ("writer", 3)]}}}


def refused(w, entry, said, why):
    assert said.get("do") in ("choose again", "stop") and said["class"] == "refused", said
    assert why in said["reason"], said
    assert entry["permit"]["body"]["permit"] not in w.observer.releases
    assert not w.rows("SELECT * FROM taken WHERE freed IS NULL AND job = %s", entry["job"])


def ready(w, **more):
    job = w.job(**more)
    machine = w.holder(job)
    return job, machine, machine.take()


@scenario("A machine chooses a free copy")
def test_a_machine_with_three_copies_chooses_a_free_one(world):
    w = world(THREE)
    _, m1, first = ready(w)
    m1.redeem(first)
    job, m1, entry = ready(w)
    choice = m1.choose(entry)
    assert choice["copy"] == 2
    assert m1.redeem(entry)["do"] == "ask again"
    (attempt,) = w.attempts(job)
    assert attempt["choice"] == choice and attempt["signout"] == "asked"
    w.work()
    assert w.parts.factory.out[job, 1]["copy"] == 2
    m1.go(entry)
    w.work(3)
    assert w.status(job)["state"] == "verified"
    assert [e["body"]["choice"] for e in w.events("choice accepted", job)] == [choice]
    assert [body["copy"] for call, body in w.parts.factory.seen if call == "sign_out" and body["job"] == job] == [2]
    assert w.observer.started == [(job, 1, "m1", "writer", 2)]


@scenario("The chosen worker is not qualified or not approved")
@pytest.mark.parametrize("change", [
    lambda f: f.workers["writer"].update(approved=False), lambda f: f.workers["writer"].update(expires="2026-01-05T10:00:00Z"),
    lambda f: f.workers["writer"].update(commands=[]), lambda f: f.workers.clear(),
    lambda f: f.profiles["text-worker"].update(qualified=False), lambda f: f.profiles["text-worker"].update(commands=[]),
    lambda f: f.profiles["text-worker"].update(expires="2026-01-05T10:00:00Z"),
])
def test_an_unfit_worker_is_refused(world, change):
    w = world()
    job, machine, entry = ready(w)
    change(w.parts.factory)
    refused(w, entry, machine.redeem(entry), "")
    assert w.events("choice refused", job) and len(w.places()) == 1


def test_another_version_of_the_worker_is_refused(world):
    w = world()
    _, machine, entry = ready(w)
    refused(w, entry, machine.redeem(entry, machine.choose(entry, version="2")), "not approved")


@scenario("The chosen worker has another profile")
def test_a_worker_with_another_profile_is_refused(world):
    plan = {
        "profiles": {"text-worker": ["turn-text"], "other-worker": ["turn-text"]},
        "workers": {"writer": "text-worker", "reader": "other-worker"},
        "machines": {"m1": {"kind": "linux", "slots": 2, "rings": ["alpha"], "copies": [("writer", 1), ("reader", 1)]}},
    }
    w = world(plan)
    _, machine, entry = ready(w)
    assert entry["profile"] == "text-worker"
    choice = machine.choose(entry, worker="reader")
    refused(w, entry, machine.redeem(entry, choice), "another profile")


@scenario("The chosen copy belongs to another machine")
@pytest.mark.parametrize("change", [
    lambda b: b.update(machine="m2"), lambda b: b.update(revision=2), lambda b: b.update(current=False),
])
def test_a_copy_that_is_not_bound_here_is_refused(world, change):
    w = world()
    _, machine, entry = ready(w)
    choice = machine.choose(entry)
    change(w.parts.enrollment.bindings["writer", choice["copy"]])
    refused(w, entry, machine.redeem(entry, choice), "")


@scenario("Two machines report one worker copy")
def test_a_copy_that_two_machines_report(world):
    w = world()
    m1, m2 = w.machines["m1"], w.machines["m2"]
    _, machine, entry = ready(w)
    assert machine is m1
    own = list(m2.copies)
    m2.copies = [*own, m1.copies[0]]
    m2.health()
    refused(w, entry, m1.redeem(entry, m1.choose(entry, copy=1)), "another machine reports")
    # The last report of a silent machine still counts, and the other copy stays usable.
    w.clock.pass_(300)
    m1.health()
    refused(w, entry, m1.redeem(entry, m1.choose(entry, copy=1)), "another machine reports")
    assert m1.redeem(entry, m1.choose(entry, copy=2))["do"] == "ask again"


@pytest.mark.parametrize("ending", ["report", "out"])
def test_a_doubled_copy_is_usable_again(world, ending):
    w = world()
    m1, m2 = w.machines["m1"], w.machines["m2"]
    own = list(m2.copies)
    m2.copies = [*own, m1.copies[0]]
    m2.health()
    _, _, entry = ready(w)
    if ending == "report":
        m2.copies = own
        m2.health()
    else:
        assert w.operator("out", machine="m2", why="lost")[0] == 200
    assert m1.redeem(entry, m1.choose(entry, copy=1))["do"] == "ask again"


@scenario("Two machines report one worker copy")
def test_a_lost_journal_does_not_give_a_doubled_copy_away(world):
    """Only the operator takes a machine out of service for this. The machine may still use the copy."""
    w = world()
    m1, m2 = w.machines["m1"], w.machines["m2"]
    m2.copies = [*m2.copies, m1.copies[0]]
    m2.health()
    _, _, entry = ready(w)
    assert m2.send_journal(lost=True)["class"] == "accepted"
    refused(w, entry, m1.redeem(entry, m1.choose(entry, copy=1)), "another machine reports")
    assert w.operator("out", machine="m2", why="checked by hand")[0] == 200
    assert m1.redeem(entry, m1.choose(entry, copy=1))["do"] == "ask again"


@scenario("One copy is chosen twice")
def test_two_attempts_choose_one_copy_at_the_same_time(world):
    w = world(THREE)
    entries = [ready(w) for _ in range(3)]
    m1 = w.machines["m1"]
    choice = m1.choose(entries[0][2], copy=2)
    answers = []
    threads = [Thread(target=lambda e=e: answers.append(m1.redeem(e, dict(choice)))) for _, _, e in entries]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(a["do"] for a in answers) == ["ask again", "choose again", "choose again"]
    assert len(w.rows("SELECT * FROM taken")) == 1


@scenario("A decision leaves the work unproven")
def test_a_copy_stays_taken_until_the_end_is_proven(world):
    w = world(THREE)
    job, m1, entry = ready(w)
    m1.redeem(entry)
    w.work()
    m1.redeem(entry)
    m1.start(entry)
    w.wait(days=1)
    assert w.decide("attempt", job=job, number=1, again=False, reason="unknown")[0] == 200
    w.health()
    w.work(3)
    assert w.parts.factory.signed_in[job, 1] == 1
    _, _, other = ready(w)
    refused(w, other, m1.redeem(other, m1.choose(other, copy=None) | {"copy": entry["choice"]["copy"]}), "another attempt")
    m1.report_end(entry)
    assert m1.redeem(other, m1.choose(other))["do"] == "ask again"
    assert other["choice"]["copy"] == entry["choice"]["copy"]


@scenario("The executor is not listed")
@pytest.mark.parametrize("program", [
    executor("another"), executor("open-bot", "2"), executor() | {"digest": "sha256:" + "0" * 64},
])
def test_an_unlisted_executor_is_refused(world, program):
    w = world()
    _, machine, entry = ready(w)
    refused(w, entry, machine.redeem(entry, machine.choose(entry, executor=program)), "not listed")


@scenario("The executor was not tested on this machine")
@pytest.mark.parametrize("where", ["escape", "setup", "profile"])
def test_a_listed_executor_without_a_test_is_refused(world, where):
    w = world({"executors": {"linux": [executor(), executor("second")]}})
    _, machine, entry = ready(w)
    found = w.parts.factory.profiles["text-worker"] if where == "profile" else w.parts.evidence.machines[machine.name][where]
    found["executors"] = [executor()]
    refused(w, entry, machine.redeem(entry, machine.choose(entry, executor=executor("second"))), "not tested")
    assert machine.redeem(entry, machine.choose(entry))["do"] == "ask again"


@scenario("A machine chooses again")
def test_another_choice_is_checked_as_the_first_one(world):
    w = world()
    job, machine, entry = ready(w)
    refused(w, entry, machine.redeem(entry, machine.choose(entry, executor=executor("x"))), "not listed")
    assert machine.redeem(entry)["do"] == "ask again"
    machine.go(entry)
    assert w.observer.starts[job] == 1


@scenario("A machine asks again while it waits")
def test_a_machine_asks_again_until_the_factory_has_signed_out(world):
    w = world()
    job, machine, entry = ready(w)
    said = machine.redeem(entry)
    assert (said["do"], said["class"]) == ("ask again", "waiting") and "inputs" not in said
    assert machine.redeem(entry)["do"] == "ask again"
    w.work()
    said = machine.redeem(entry)
    assert said["do"] == "start" and said["inputs"] == {"text": "abc"}
    assert w.observer.counts()["permits_that_released_input"] == 1
    assert len(w.rows("SELECT * FROM choices")) == 1 and job


@scenario("A machine has no choices left")
def test_a_machine_uses_up_its_choices(world):
    w = world({"limits": {"choices": 2}})
    job, machine, entry = ready(w)
    for left in (1, 0):
        said = machine.redeem(entry, machine.choose(entry, executor=executor("x")))
        assert (said["do"], said["choices_left"]) == ("choose again", left)
    said = machine.redeem(entry, machine.choose(entry))
    refused(w, entry, said, "no choice is left")
    assert said["do"] == "stop" and w.attempts(job)[0]["state"] == "open"
    w.clock.pass_(601)
    w.health()
    w.work(2)
    assert [a["machine"] for a in w.attempts(job)] == ["m1", "m2"], "it does not go back to that machine"


def test_a_refusal_with_another_cause_uses_up_no_choice(world):
    w = world({"limits": {"choices": 1}})
    _, machine, entry = ready(w)
    choice = machine.choose(entry)
    w.operator("freeze")
    for _ in range(3):
        refused(w, entry, machine.redeem(entry, dict(choice)), "frozen")
    w.operator("unfreeze")
    assert machine.redeem(entry, dict(choice))["do"] == "ask again"


@pytest.mark.parametrize("change, why", [
    ({"worker": "nobody"}, "not bound"), ({"copy": 99}, "not bound"), ("worker", "does not know this worker"),
])
def test_an_unknown_worker_or_copy_uses_up_a_choice(world, change, why):
    w = world({"limits": {"choices": 1}})
    job, machine, entry = ready(w)
    choice = machine.choose(entry)
    if change == "worker":
        w.parts.factory.workers.clear()
    else:
        choice |= change
    refused(w, entry, machine.redeem(entry, choice), why)
    refused(w, entry, machine.redeem(entry, machine.choose(entry)), "no choice is left")
    assert [c["counted"] for c in w.rows("SELECT * FROM choices")] == [True] and job


def test_a_choice_for_a_place_that_is_gone_signs_nothing_out(world):
    w = world()
    job, machine, entry = ready(w)
    w.operator("out", machine=machine.name, why="a check")
    w.operator("back", machine=machine.name, nothing_runs=True, nothing_remains=True)
    said = machine.redeem(entry)
    assert said["do"] == "stop" and "place" in said["reason"]
    w.work(2)
    assert not w.parts.factory.calls["sign_out"] and not w.rows("SELECT * FROM taken") and job


@scenario("A machine changes an accepted choice")
@pytest.mark.parametrize("change", [{"copy": 2}, {"worker": "other"}, {"executor": executor("x")}, {"version": "2"}])
@pytest.mark.parametrize("fresh", [True, False])
def test_an_accepted_choice_stays(world, change, fresh):
    w = world()
    job, machine, entry = ready(w)
    machine.redeem(entry)
    accepted, nonce = entry["choice"], entry["nonce"]
    said = machine.redeem(entry, accepted | change, nonce="n-new" if fresh else nonce)
    assert said["do"] == "stop" and said["class"] == "refused"
    assert w.attempts(job)[0]["choice"] == accepted
    assert w.events("refused permit", job)


@scenario("Several copies of one worker work at once")
def test_three_copies_of_one_worker_run_at_the_same_time(world):
    w = world()
    entries = [ready(w) for _ in range(3)]
    assert sorted(m.name for _, m, _ in entries) == ["m1", "m1", "m2"]
    for _, machine, entry in entries:
        assert machine.redeem(entry)["do"] == "ask again"
    w.work()
    for _, machine, entry in entries:
        assert machine.redeem(entry)["do"] == "start"
        machine.start(entry)
        machine.report_start(entry)
    counts = w.observer.counts()
    assert (counts["starts"], counts["most_starts_of_one_job"], counts["most_running_at_once"]) == (3, 1, 3)
    assert {s[3] for s in w.observer.started} == {"writer"} and len({s[4] for s in w.observer.started}) == 3


@scenario("The program tries to take a worker copy twice")
def test_the_database_refuses_a_copy_that_is_taken(world):
    w = world()
    (_, machine, entry), (other, _, _) = ready(w), ready(w)
    machine.redeem(entry)
    with pytest.raises(IntegrityError), w.service.store.change() as tx:
        tx.add("taken", job=other, number=1, worker="writer", copy=entry["choice"]["copy"])


@scenario("A choice comes for a closed attempt")
def test_a_choice_for_a_stopped_attempt(world):
    w = world()
    job, machine, entry = ready(w)
    w.stop(job)
    refused(w, entry, machine.redeem(entry), "not open")
    w.work(2)
    assert not w.parts.factory.calls["sign_out"] and not w.rows("SELECT * FROM taken")


@scenario("A refused choice is repeated")
def test_a_repeat_of_a_refused_choice_gets_the_same_refusal(world):
    w = world({"limits": {"choices": 2}})
    _, machine, entry = ready(w)
    wrong = machine.choose(entry, executor=executor("x"))
    first = machine.redeem(entry, wrong, nonce="n-1")
    assert first["choices_left"] == 1
    for _ in range(4):
        assert machine.redeem(entry, wrong, nonce="n-1") == first
    assert machine.redeem(entry, machine.choose(entry, executor=executor("y")), nonce="n-1")["do"] == "stop"
    assert machine.redeem(entry, machine.choose(entry), nonce="n-2")["do"] == "ask again"


def test_a_repeat_gets_the_same_refusal_also_after_another_one(world):
    w = world({"limits": {"choices": 3}})
    _, machine, entry = ready(w)
    wrong = [machine.choose(entry, executor=executor(name)) for name in "xy"]
    said = [machine.redeem(entry, choice, nonce=f"n-{n}") for n, choice in enumerate(wrong)]
    assert [one["choices_left"] for one in said] == [2, 1]
    assert [machine.redeem(entry, choice, nonce=f"n-{n}") for n, choice in enumerate(wrong)] == said
    assert machine.redeem(entry, machine.choose(entry), nonce="n-2")["do"] == "ask again"


@pytest.mark.parametrize("change", [{"lease": "lease-m1-0"}, {"more": 1}, {"at": None}, "no lease"])
def test_a_first_choice_with_another_host_proof_gets_the_order_to_stop(world, change):
    """A repeat could not help, because the machine has only one lease and one way to write a proof."""
    w = world()
    job, machine, entry = ready(w)
    body = {"host": machine.name, "lease": machine.setup["lease"]["lease"], "permit": entry["permit"]["body"]["permit"], "nonce": "n-1", "at": w.clock.now()}
    body = {k: v for k, v in body.items() if k != "lease"} if change == "no lease" else body | change
    said = machine.redeem(entry, nonce="n-1", proof=body | {"signature": sign(machine.key, body)})
    assert said["do"] == "stop" and w.attempts(job)[0]["choice"] is None
    assert machine.redeem(entry, nonce="n-2")["do"] == "ask again", "the permit itself is still good"


# The sign-out


@scenario("The factory refuses the sign-out", "The factory refuses and nothing changes")
def test_a_refused_sign_out_closes_the_attempt(world):
    w = world()
    job, machine, entry = ready(w)
    other = "somebody-else"
    w.parts.factory.out[other, 1] = {"job": other, "number": 1, "machine": "m9", "worker": "writer", "copy": 1}
    assert machine.redeem(entry)["do"] == "ask again"
    w.work()
    first = w.attempts(job)[0]
    assert (first["closed"], first["signout"]) == ("never started", "refused")
    assert machine.redeem(entry)["do"] == "stop" and not w.observer.releases
    w.work()
    assert [a["machine"] for a in w.attempts(job)] == ["m1", "m2"]
    # The other machine returns it too. Then the job waits, and it does not go back.
    m2 = w.machines["m2"]
    m2.give_back(m2.take())
    w.work(3)
    assert len(w.attempts(job)) == 2 and len(w.events("place released", job)) == 2


@scenario("The factory does not answer")
@pytest.mark.parametrize("fault", ["silent", "lost", "stranger"])
def test_a_silent_factory_releases_nothing(world, fault):
    w = world()
    job, machine, entry = ready(w)
    w.parts.factory.always("sign_out", fault)
    machine.redeem(entry)
    for _ in range(3):
        w.work()
        assert machine.redeem(entry)["do"] == "ask again"
    assert w.attempts(job)[0]["state"] == "open" and not w.observer.releases
    asked = [str(sorted(b.items())) for call, b in w.parts.factory.seen if call == "sign_out"]
    assert len(set(asked)) <= 1
    w.parts.factory.heal()
    w.work()
    assert machine.redeem(entry)["do"] == "start"
    assert len(w.parts.factory.out) == 1


@scenario("A job is cancelled while the factory is silent", "The permit expires while the factory is silent")
@pytest.mark.parametrize("ending", ["stop", "expiry"])
def test_an_attempt_ends_while_the_factory_is_silent(world, ending):
    w = world()
    job, machine, entry = ready(w)
    w.parts.factory.always("sign_out", "silent")
    w.parts.factory.always("report_end", "silent")
    machine.redeem(entry)
    if ending == "stop":
        w.stop(job)
    else:
        w.wait(601)
    first = w.attempts(job)[0]
    assert (first["state"], first["closed"]) == ("closed", "never started")
    assert len(w.events("place released", job)) == 1
    assert not w.rows("SELECT * FROM taken WHERE freed IS NOT NULL")
    w.work(2)
    w.parts.factory.heal()
    w.work(2)
    assert len({(r["job"], r["number"]) for r in w.parts.factory.reports}) == 1
    assert w.rows("SELECT * FROM taken WHERE freed IS NOT NULL") and not w.observer.releases


@scenario("The factory answers too late")
def test_a_late_sign_out_is_signed_in_once(world):
    w = world()
    job, machine, entry = ready(w)
    w.parts.factory.always("sign_out", "lost")
    machine.redeem(entry)
    w.work()
    assert w.parts.factory.out, "the factory signed out, and nobody heard it"
    w.stop(job)
    w.parts.factory.heal()
    w.work(3)
    assert not w.parts.factory.out and w.parts.factory.signed_in[job, 1] == 1
    assert machine.redeem(entry)["do"] == "stop" and not w.observer.releases


@scenario("The factory answers too late")
def test_a_sign_out_after_the_confirmed_end_is_signed_in_once(world):
    """This factory confirms an end that it knows nothing about, and signs the copy out later."""
    w = world()
    job, machine, entry = ready(w)
    factory = w.parts.factory
    factory.sign_out = lambda body: {"state": "waits"}
    machine.redeem(entry)
    w.stop(job)
    w.work(2)
    assert factory.reports and not factory.out
    factory.ended.clear()
    del factory.sign_out
    w.work(3)
    assert not factory.out and factory.signed_in[job, 1] == 1 and not w.observer.releases
    assert not w.rows("SELECT * FROM messages WHERE confirmed IS NULL AND part = 'factory'")


@scenario("A difference is not on the list", "A listed exception applies")
def test_a_saved_copy_of_the_record_is_no_sign_out(world):
    """The machine reports a free copy, and only the factory's own answer releases input."""
    w = world()
    _, machine, entry = ready(w)
    w.parts.factory.always("sign_out", "silent")
    assert machine.redeem(entry)["do"] == "ask again", "the service checked the machine's own choice"
    w.health()
    w.work(3)
    assert machine.redeem(entry)["do"] == "ask again" and not w.observer.releases


def test_a_late_sign_out_of_one_job_is_news_for_another(world):
    """The factory signs out after it confirmed the end, so it refuses the copy to the next job for a while."""
    w = world({"machines": {"m1": {"kind": "linux", "slots": 2, "rings": ["alpha"], "copies": [("writer", 1)]}}})
    factory, open_ = w.parts.factory, w.parts.factory.out

    def sign_out(body):
        spot = body["job"], body["number"]
        if spot not in open_ and any((o["worker"], o["copy"]) == (body["worker"], body["copy"]) for o in open_.values()):
            return {"state": "refused", "reason": "signed out elsewhere"}
        open_[spot] = {k: body[k] for k in ("job", "number", "machine", "worker", "copy")}
        return {"state": "given"}

    factory.sign_out = sign_out
    first, machine, entry = placed(w)
    machine.redeem(entry)
    factory.fail("sign_out", "silent")
    w.work()
    w.stop(first)
    machine.close(entry)
    second = w.job()
    assert machine.redeem(machine.take(second))["do"] == "ask again"
    factory.fail("report_end", "silent")
    w.work(4)
    assert not open_ and w.attempts(second)[0]["signout"] == "refused"
    w.work(2)
    assert len(w.attempts(second)) == 2
