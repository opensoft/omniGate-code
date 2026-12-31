"""Which machine gets a job, why another one does not, and what the permit binds."""

from threading import Thread

import pytest
from psycopg.errors import IntegrityError

from omnigate.service import authority, closing, moments, placement
from omnigate.service.identity import signed

scenario = pytest.mark.scenario
ONE = {"machines": {"m1": {"kind": "linux", "slots": 2, "rings": ["alpha"], "copies": [("writer", 1), ("writer", 2)]}}}
TIGHT = {"machines": {"m1": {"kind": "linux", "slots": 1, "rings": ["alpha"], "copies": [("writer", 1), ("writer", 2)]}}}


def waits(w, job, text=""):
    w.work(2)
    assert not w.attempts(job) and not w.places()
    why = w.rows("SELECT waits FROM jobs WHERE job = %s", job)[0]["waits"]
    assert text in why, why


@scenario("The service names no worker")
def test_a_placed_job_names_one_machine_and_nobody_else(world):
    w = world()
    job = w.job()
    (attempt,) = w.attempts(job)
    assert attempt["machine"] in w.machines
    assert (attempt["worker"], attempt["copy"], attempt["choice"], attempt["signout"]) == (None, None, None, None)
    (place,) = w.places()
    assert (place["machine"], place["ring"], place["charge"]) == (attempt["machine"], "alpha", [550, 2**20 + 2**10, 2**20, 1])


@scenario("A permit is issued")
def test_the_permit_binds_everything_and_leaves_the_choice_open(world):
    w = world()
    job = w.job()
    machine = w.holder(job)
    shown = machine.take()["permit"]
    body = shown["body"]
    assert signed(w.service.public, body, shown["signature"])
    bound = {
        "mode", "run", "recovery", "job", "attempt", "machine", "lease", "skill", "profile", "policy", "ring", "class", "level",
        "launcher", "inputs", "order", "job_digest", "command", "issued", "expires", "start_by", "run_by", "offline_minutes",
    }
    assert all(body[name] not in (None, "", {}) for name in bound)
    assert body["added_later"] == ["worker", "worker_version", "worker_copy", "executor", "binding_revision", "sign_out"]
    unused = {
        "agent", "model", "key", "spending_limit", "sandbox", "runtime_capability_grant", "persona",
        "behavioral_evidence", "procedure_releases", "context_decisions",
    }
    assert unused <= set(body["not_used"])
    assert set(body) == bound | {"version", "permit", "added_later", "not_used"}
    assert body["expires"] < body["start_by"] < body["run_by"] and body["offline_minutes"] <= 60
    assert not {"worker", "copy", "executor"} & set(body)


@scenario("Every machine of the ring is busy")
def test_a_job_waits_for_its_own_ring(world):
    plan = {
        "rings": {
            "alpha": {"source": "source-alpha", "tenant": "tenant-alpha", "mode": "private", "data": "released"},
            "beta": {"source": "source-beta", "tenant": "tenant-beta", "mode": "private", "data": "released"},
        },
        "machines": TIGHT["machines"] | {"m2": {"kind": "linux", "slots": 2, "rings": ["beta"], "copies": [("writer", 3)]}},
    }
    w = world(plan)
    first, second = w.job(ring="alpha"), w.job(ring="alpha")
    assert len(w.attempts(first)) == 1 and not w.attempts(second)
    assert [p["ring"] for p in w.places()] == ["alpha"]
    w.machines["m1"].go()
    w.work(3)
    assert w.attempts(second)[0]["machine"] == "m1"


@scenario("Two jobs compete for the last place")
def test_two_jobs_for_the_last_place(world):
    w = world(TIGHT)
    jobs = [w.request() for _ in range(6)]
    for made in jobs:
        w.submit(made)
    w.service.send()
    threads = [Thread(target=placement.place, args=(w.service,)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(w.places()) == 1 and len(w.rows("SELECT * FROM attempts")) == 1
    # The job with the place starts. The others wait while it runs.
    job, machine = w.places()[0]["job"], w.machines["m1"]
    w.work()
    entry = machine.take()
    assert machine.redeem(entry)["do"] == "ask again"
    w.work()
    assert machine.redeem(entry)["do"] == "start" and machine.start(entry)
    machine.report_start(entry)
    w.work(3)
    assert machine.take() is None and [place["job"] for place in w.places()] == [job]
    assert w.observer.starts == {job: 1}


@scenario("The program tries to open a second attempt")
def test_the_database_refuses_a_second_open_attempt(world):
    w = world()
    job = w.job()
    with pytest.raises(IntegrityError), w.service.store.change() as tx:
        tx.add("attempts", job=job, number=2, placed=tx.number, recovery=1, machine="m2")
    assert len(w.attempts(job)) == 1


@scenario("A machine reports no fitting worker")
def test_a_machine_without_a_fitting_copy_gets_no_job(world):
    w = world()
    w.machines["m1"].copies = [{"worker": "other", "version": "1", "copy": 9, "profile": "another-profile"}]
    w.machines["m2"].copies = []
    w.health()
    job = w.job()
    waits(w, job, "no fitting worker copy")
    w.machines["m2"].copies = [{"worker": "writer", "version": "1", "copy": 3, "profile": "text-worker"}]
    w.health()
    w.work()
    assert w.attempts(job)[0]["machine"] == "m2"


@scenario("Two jobs meet one worker copy")
def test_two_jobs_for_one_worker_copy(world):
    plan = {"machines": {"m1": {"kind": "linux", "slots": 2, "rings": ["alpha"], "copies": [("writer", 1)]}}}
    w = world(plan)
    first, second = w.job(), w.job()
    assert w.attempts(first) and not w.attempts(second)
    entry = w.machines["m1"].take()
    w.machines["m1"].redeem(entry)
    w.work()
    assert not w.attempts(second), "the copy is taken now"
    w.machines["m1"].go(entry)
    w.work(3)
    assert w.attempts(second)


def test_a_second_job_goes_to_the_other_machine_of_the_ring(world):
    plan = {"machines": {
        "m1": {"kind": "linux", "slots": 2, "rings": ["alpha"], "copies": [("writer", 1)]},
        "m2": {"kind": "linux", "slots": 2, "rings": ["alpha"], "copies": [("writer", 2)]},
    }}
    w = world(plan)
    assert [w.attempts(w.job())[0]["machine"] for _ in range(2)] == ["m1", "m2"]


@scenario("The only fitting copy is not free yet", "A worker copy is used again")
def test_a_copy_is_free_only_after_the_factory_confirmed(world):
    plan = {"machines": {"m1": {"kind": "linux", "slots": 2, "rings": ["alpha"], "copies": [("writer", 1)]}}}
    w = world(plan)
    first = w.job()
    w.parts.factory.always("report_end", "silent")
    w.machines["m1"].go()
    w.work(2)
    assert w.status(first)["state"] == "verified"
    second = w.job()
    waits(w, second, "no fitting worker copy")
    w.parts.factory.heal()
    w.work(2)
    assert w.attempts(second)[0]["machine"] == "m1"
    w.machines["m1"].go()
    w.work(3)
    assert w.status(second)["state"] == "verified"
    assert [s[4] for s in w.observer.started] == [1, 1]


# Evidence


def lease(w):
    return w.parts.enrollment.leases["m1"]


def evidence(w):
    return w.parts.evidence.machines["m1"]


def ring(w):
    return w.parts.rings.machines["m1"]


@scenario("Evidence is too old")
def test_old_evidence_excludes_a_machine(world):
    w = world(ONE)
    w.clock.pass_(121)
    job = w.job()
    waits(w, job, "health report is too old")
    w.clock.pass_(days=30)
    w.health()
    waits(w, job, "escape test is too old")


def test_an_escape_test_of_exactly_thirty_days_still_counts(world):
    w = world(ONE)
    evidence(w)["escape"]["tested"] = moments.later(w.clock.now(), days=-30)
    assert w.attempts(w.job())


@scenario("A security update has waited too long")
def test_a_waiting_security_update_excludes_a_machine(world):
    w = world(ONE)
    evidence(w)["update_waits_since"] = moments.later(w.clock.now(), days=-7)
    job = w.job()
    waits(w, job, "security update")
    evidence(w)["update_waits_since"] = moments.later(w.clock.now(), 1, days=-7)
    w.work()
    assert w.attempts(job)


@scenario("A ring requirement is missing")
@pytest.mark.parametrize("change", [
    lambda w: ring(w).update(consent=None), lambda w: ring(w)["plan"].update(selected={}), lambda w: ring(w).update(work=False),
    lambda w: evidence(w)["qualified"].update(alpha={}), lambda w: ring(w)["memberships"].clear(),
])
def test_a_missing_ring_requirement_excludes_a_machine(world, change):
    w = world()
    change(w)
    assert w.attempts(w.job())[0]["machine"] == "m2"


@pytest.mark.parametrize("change", [
    lambda w: lease(w).update(current=False), lambda w: lease(w).update(expires="2026-01-05T10:00:00Z"),
    lambda w: lease(w).update(machine="m2"), lambda w: w.parts.enrollment.leases.pop("m1"),
    lambda w: evidence(w)["setup"].update(signed=False), lambda w: evidence(w)["setup"].update(digest="sha256:" + "0" * 64),
    lambda w: evidence(w)["setup"].update(executors=[]), lambda w: evidence(w)["setup"].pop("executors"),
    lambda w: evidence(w)["escape"].update(passed=False), lambda w: evidence(w)["escape"].update(level=2),
    lambda w: evidence(w)["escape"].update(networks=["approved"]), lambda w: evidence(w)["escape"].update(executors=[]),
    lambda w: evidence(w)["escape"].update(tested="2026-02-01T00:00:00Z"), lambda w: evidence(w).update(machine="m2"),
    lambda w: evidence(w)["qualified"]["alpha"]["text-worker"].update(expires="2026-01-05T10:00:00Z"),
    lambda w: evidence(w).update(state="withdrawn"), lambda w: w.parts.evidence.machines.pop("m1"),
    lambda w: ring(w)["memberships"]["alpha"].update(expires="2026-01-05T10:00:00Z"), lambda w: ring(w).update(verified=False),
    lambda w: w.parts.rings.machines.pop("m1"),
])
def test_missing_old_or_conflicting_evidence_excludes_a_machine(world, change):
    w = world()
    change(w)
    assert w.attempts(w.job())[0]["machine"] == "m2"
    look = w.operator("look")[1]
    assert next(m for m in look["machines"] if m["machine"] == "m1")


@pytest.mark.parametrize("change", [
    lambda f: f.profiles["text-worker"].update(qualified=False), lambda f: f.profiles["text-worker"].update(commands=[]),
    lambda f: f.profiles["text-worker"].update(expires="2026-01-05T10:00:00Z"), lambda f: f.profiles["text-worker"].update(executors=[]),
    lambda f: f.profiles.clear(),
])
def test_an_unqualified_profile_gets_no_job(world, change):
    w = world()
    change(w.parts.factory)
    waits(w, w.job())


@pytest.mark.parametrize("report", [
    {"online": False}, {"idle": False}, {"battery": True}, {"enforced": False}, {"zone": "Asia/Tokyo"}, {"safe": [100, 1, 1, 1]},
])
def test_a_machine_that_cannot_work_now_gets_no_job(world, report):
    w = world(ONE)
    job = w.request()
    w.machines["m1"].health(**report)
    w.submit(job)
    waits(w, job["envelope"]["job_id"], "the ring rules say")


def test_an_old_report_does_not_become_new_on_its_way(world):
    w = world(ONE)
    w.clock.pass_(500)
    w.machines["m1"].call("health", {"report": w.machines["m1"].report | {"at": moments.later(w.clock.now(), -400), "copies": w.machines["m1"].copies}, "attempts": []})
    waits(w, w.job(), "too old")


def test_a_silent_part_places_nothing(world):
    w = world()
    w.parts.evidence.always("machine", "silent")
    waits(w, w.job(), "did not answer")


def test_a_withdrawn_approval_places_nothing(world):
    w = world()
    made = w.request()
    w.submit(made)
    w.parts.approval.jobs[made["envelope"]["job_id"]]["current"] = False
    waits(w, made["envelope"]["job_id"], "approval is not current")


# A further attempt


@scenario("An attempt never started", "A permit expires unused")
def test_an_expired_permit_allows_a_further_attempt(world):
    w = world()
    job = w.job()
    w.clock.pass_(601)
    closing.timers(w.service)
    (first,) = w.attempts(job)
    assert (first["state"], first["closed"]) == ("closed", "never started")
    assert not w.places() and len(w.events("place released", job)) == 1
    w.health()
    w.work()
    assert [a["number"] for a in w.attempts(job)] == [1, 2]


def test_the_choice_of_a_machine_checks_the_records_again(world):
    """The answers of the other parts are older than the change that uses them."""
    w = world(TIGHT)
    for _ in range(2):
        w.submit()
    w.service.send()
    jobs = w.rows("SELECT * FROM jobs ORDER BY accepted")
    both = [(j["job"], authority.gather(w.service, j, "m1", "alpha", "text-worker")) for j in jobs]
    answers = [placement.put(w.service, job, "m1", "text-worker", facts) for job, facts in both]
    assert answers[0] == [] and "capacity_exhausted" in answers[1][-1]
    assert len(w.places()) == 1


@pytest.mark.parametrize("change", [{"work_class": "storage"}, {"data": "public"}, {"source": "another"}])
def test_a_ring_that_changed_since_the_submission_gets_no_attempt(world, change):
    w = world()
    w.parts.approval.always("claim", "silent")
    made = w.request()
    assert w.submit(made)[0] == 200
    w.parts.rings.rings["alpha"].update(change)
    w.parts.approval.heal()
    w.work(3)
    assert not w.attempts(made["envelope"]["job_id"]) and not w.places()
