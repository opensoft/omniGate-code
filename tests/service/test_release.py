"""The permit is redeemed once, after every check, and a repeat gets nothing more."""

import pytest

from omnigate.service import authority, moments
from omnigate.service.identity import sign
from testkit.machine import Lost
from testkit.world import executor

scenario = pytest.mark.scenario
PAST = "2026-01-05T10:00:00Z"


def signed_out(w, **more):
    """One job up to the point where only the redemption is missing."""
    job = w.job(**more)
    machine = w.holder(job)
    entry = machine.take()
    assert machine.redeem(entry)["do"] == "ask again"
    w.work()
    return job, machine, entry


def fails(w, job, machine, entry, **more):
    said = machine.redeem(entry, **more)
    assert said["do"] == "stop" and "inputs" not in said, said
    assert not w.observer.releases and not machine.start(entry) and not w.observer.starts
    assert w.events("input refused", job) or w.events("refused permit", job)
    return said


@scenario("The approval is withdrawn just before the start")
def test_a_withdrawn_approval_stops_the_redemption(world):
    w = world()
    job, machine, entry = signed_out(w)
    w.parts.approval.jobs[job]["current"] = False
    fails(w, job, machine, entry)


@scenario("A stop is requested before the redemption")
def test_a_stop_before_the_redemption(world):
    w = world()
    job, machine, entry = signed_out(w)
    status, said = w.stop(job)
    assert status == 200 and said["stop"]["requested"] and not said["stop"]["confirmed"]
    fails(w, job, machine, entry)


ENDS = {
    "approval": lambda w, m, c: w.parts.approval.jobs.clear(),
    "consent": lambda w, m, c: w.parts.rings.machines[m]["consent"].update(expires=PAST),
    "membership": lambda w, m, c: w.parts.rings.machines[m]["memberships"]["alpha"].update(status="revoked"),
    "selection": lambda w, m, c: w.parts.rings.machines[m]["plan"].update(selected={}),
    "work": lambda w, m, c: w.parts.rings.machines[m].update(work=False),
    "source": lambda w, m, c: w.parts.rings.rings["alpha"].update(source="another"),
    "kind of work": lambda w, m, c: w.parts.rings.rings["alpha"].update(work_class="storage"),
    "data class": lambda w, m, c: w.parts.rings.rings["alpha"].update(data="public"),
    "owner's stop": lambda w, m, c: w.parts.rings.machines[m]["controls"].update(alpha={"action": "stop", "until": "2026-01-05T10:00:00Z"}),
    "data": lambda w, m, c: w.parts.rings.unreleased.update(w.requests),
    "lease": lambda w, m, c: w.parts.enrollment.leases[m].update(current=False),
    "lease time": lambda w, m, c: w.parts.enrollment.leases[m].update(expires=PAST),
    "qualification": lambda w, m, c: w.parts.factory.profiles["text-worker"].update(qualified=False),
    "ring qualification": lambda w, m, c: w.parts.evidence.machines[m]["qualified"].clear(),
    "worker": lambda w, m, c: w.parts.factory.workers["writer"].update(approved=False),
    "binding": lambda w, m, c: w.parts.enrollment.bindings["writer", c].update(current=False),
    "binding revision": lambda w, m, c: w.parts.enrollment.bindings["writer", c].update(revision=9),
    "isolation": lambda w, m, c: w.parts.evidence.machines[m]["escape"].update(passed=False),
    "setup": lambda w, m, c: w.parts.evidence.machines[m]["setup"].update(digest="sha256:" + "0" * 64),
    "update": lambda w, m, c: w.parts.evidence.machines[m].update(update_waits_since="2025-12-20T00:00:00Z"),
    "executor": lambda w, m, c: w.parts.evidence.machines[m]["escape"].update(executors=[executor("x")]),
    "sign-out": lambda w, m, c: w.parts.factory.out.clear(),
}


@scenario("Evidence ends before the redemption")
@pytest.mark.parametrize("name", ENDS)
def test_whatever_ends_before_the_redemption_stops_it(world, name):
    w = world()
    job, machine, entry = signed_out(w)
    ENDS[name](w, machine.name, entry["choice"]["copy"])
    fails(w, job, machine, entry)


@pytest.mark.parametrize("role, call", [("approval", "approval"), ("rings", "machine"), ("evidence", "machine"), ("enrollment", "genuine")])
def test_a_silent_part_releases_nothing(world, role, call):
    w = world()
    _, machine, entry = signed_out(w)
    w.parts.all[role].always(call, "silent")
    assert machine.redeem(entry)["do"] == "stop" and not w.observer.releases


@scenario("The host proof does not fit")
@pytest.mark.parametrize("change", [
    {"host": "m2"}, {"lease": "lease-m1-0"}, {"permit": "p-other"}, {"nonce": "n-other"}, {"at": "2026-01-05T09:58:00Z"},
    {"at": "2026-01-05T10:10:00Z"}, {"at": None}, "missing", "forged",
])
def test_a_wrong_host_proof(world, change):
    w = world()
    job, machine, entry = signed_out(w)
    if change == "missing":
        proof = {}
    elif change == "forged":
        proof = machine.proof(entry["permit"], entry["nonce"]) | {"at": moments.later(w.clock.now(), 1)}
    else:
        proof = machine.proof(entry["permit"], entry["nonce"], **change)
    fails(w, job, machine, entry, proof=proof)
    assert machine.redeem(entry)["do"] == "start", "the permit itself is still good"


@scenario("The lease is renewed after the permit was issued")
def test_a_renewed_lease_keeps_the_permit(world):
    w = world()
    _, machine, entry = signed_out(w)
    lease = w.parts.enrollment.leases[machine.name]
    lease.update(lease="lease-new", expires="2026-04-01T00:00:00Z")
    machine.setup["lease"]["lease"] = "lease-new"
    assert machine.redeem(entry)["do"] == "start"


def test_a_renewed_lease_with_another_profile_does_not(world):
    w = world()
    job, machine, entry = signed_out(w)
    w.parts.enrollment.leases[machine.name].update(lease="lease-new", profile="another")
    machine.setup["lease"]["lease"] = "lease-new"
    fails(w, job, machine, entry)


@scenario("A permit is used wrongly")
@pytest.mark.parametrize("how", ["new value", "expired", "another machine"])
def test_a_permit_is_used_wrongly(world, how):
    w = world()
    job, machine, entry = signed_out(w)
    if how == "new value":
        assert machine.redeem(entry)["do"] == "start"
        said = machine.redeem(entry, nonce="n-new")
    elif how == "expired":
        w.clock.pass_(600)
        said = machine.redeem(entry)
    else:
        other = next(m for m in w.machines.values() if m is not machine)
        stolen = other.entry(job, 1)
        stolen["permit"] = entry["permit"]
        said = other.redeem(stolen, entry["choice"], entry["nonce"])
    assert said["do"] == "stop" and "inputs" not in said
    assert w.events("refused permit", job)
    assert w.observer.counts()["most_values_for_one_permit"] == (1 if how == "new value" else 0)


def test_a_permit_that_the_service_did_not_sign(world):
    w = world()
    job, machine, entry = signed_out(w)
    good = entry["permit"]
    entry["permit"] = {"body": good["body"] | {"expires": "2027-01-01T00:00:00Z"}, "signature": good["signature"]}
    assert machine.redeem(entry)["do"] == "stop"
    assert w.events("refused permit") and not w.observer.releases and job


@scenario("The answer to a redemption is lost")
def test_a_lost_answer_is_repeated(world):
    w = world()
    job, machine, entry = signed_out(w)
    with pytest.raises(Lost):
        machine.redeem(entry, lose=True)
    said = machine.redeem(entry)
    assert said["do"] == "start" and said["choice"] == entry["choice"]
    machine.go(entry)
    counts = w.observer.counts()
    assert counts["starts"] == 1 and counts["answers_with_input"] >= 2 and counts["most_values_for_one_permit"] == 1
    assert len(w.rows("SELECT * FROM redemptions")) == 1 and job


def test_no_repeat_after_the_start_was_reported(world):
    w = world()
    _, machine, entry = signed_out(w)
    machine.redeem(entry)
    machine.start(entry)
    machine.report_start(entry)
    assert machine.redeem(entry)["do"] == "stop"


@scenario("A repeat carries another choice")
@pytest.mark.parametrize("change", [{"worker": "other"}, {"copy": 9}, {"executor": executor("x")}])
def test_a_repeat_with_another_choice(world, change):
    w = world()
    job, machine, entry = signed_out(w)
    machine.redeem(entry)
    before = w.observer.counts()["answers_with_input"]
    said = machine.redeem(entry, entry["choice"] | change)
    assert said["do"] == "stop" and w.observer.counts()["answers_with_input"] == before
    assert w.events("refused permit", job)


@scenario("A repeat comes too late")
def test_a_repeat_after_the_permit_has_expired(world):
    w = world()
    job, machine, entry = signed_out(w)
    with pytest.raises(Lost):
        machine.redeem(entry, lose=True)
    w.clock.pass_(600)
    machine.health()
    w.work()
    assert machine.redeem(entry)["do"] == "stop"
    assert w.attempts(job)[0]["state"] == "open" and len(w.places()) == 1


@scenario("Authority ends between a redemption and its repeat")
@pytest.mark.parametrize("name", [*(n for n in ENDS if n != "sign-out"), "stop"])
def test_authority_ends_before_the_repeat(world, name):
    w = world()
    job, machine, entry = signed_out(w)
    with pytest.raises(Lost):
        machine.redeem(entry, lose=True)
    if name == "stop":
        w.stop(job)
    else:
        ENDS[name](w, machine.name, entry["choice"]["copy"])
    said = machine.redeem(entry)
    assert said["do"] == "stop" and "inputs" not in said
    assert w.observer.counts()["answers_with_input"] == 1


@scenario("A repeat comes after a decision")
@pytest.mark.parametrize("again", [True, False])
def test_a_repeat_after_a_decision(world, again):
    w = world({"limits": {"permit_seconds": 90000, "start_seconds": 1}})
    job, machine, entry = signed_out(w)
    with pytest.raises(Lost):
        machine.redeem(entry, lose=True)
    w.wait(3700)
    assert w.attempts(job)[0]["state"] == "held"
    assert w.decide("attempt", job=job, number=1, again=again, reason="lost")[0] == 200
    w.health()
    said = machine.redeem(entry)
    assert said["do"] == "stop" and "inputs" not in said


@scenario("A repeat comes after the machine was out of service")
def test_a_repeat_after_the_machine_was_out_of_service(world):
    w = world()
    job, machine, entry = signed_out(w)
    with pytest.raises(Lost):
        machine.redeem(entry, lose=True)
    w.operator("out", machine=machine.name, why="check")
    assert machine.redeem(entry)["do"] == "stop"
    assert w.operator("back", machine=machine.name, nothing_runs=True, nothing_remains=True)[0] == 200
    said = machine.redeem(entry)
    assert said["do"] == "stop" and w.observer.counts()["answers_with_input"] == 1 and job


@scenario("A repeat comes during an operator's freeze")
def test_a_freeze_does_not_stop_a_repeat(world):
    w = world()
    _, machine, entry = signed_out(w)
    with pytest.raises(Lost):
        machine.redeem(entry, lose=True)
    w.operator("freeze")
    said = machine.redeem(entry)
    assert said["do"] == "start" and said["choice"] == entry["choice"]


@scenario("A waiting machine meets an operator's freeze", "A permit was launched before the freeze")
def test_a_freeze_stops_a_first_redemption(world):
    w = world()
    _, machine, entry = signed_out(w)
    w.operator("freeze")
    for _ in range(3):
        assert machine.redeem(entry)["do"] == "ask again"
    assert not w.observer.releases
    w.operator("unfreeze")
    assert machine.redeem(entry)["do"] == "start"


def test_an_unproven_sign_out_means_ask_again(world):
    w = world()
    _, machine, entry = signed_out(w)
    w.parts.factory.fail("confirm", "silent")
    assert machine.redeem(entry)["do"] == "ask again"
    assert machine.redeem(entry)["do"] == "start"


def test_a_genuine_proof_without_a_lease_is_refused_and_recorded(world):
    w = world()
    job, machine, entry = signed_out(w)
    proof = machine.proof(entry["permit"], entry["nonce"])
    shown = {k: v for k, v in proof.items() if k not in ("lease", "signature")}
    said = fails(w, job, machine, entry, proof=shown | {"signature": sign(machine.key, shown)})
    assert "lease" in said["reason"]


def test_a_sign_out_that_arrives_during_the_redemption_is_no_stop(world):
    """The factory said no a moment ago, and its yes is stored before the redemption is decided."""
    w = world()
    job = w.job()
    machine = w.holder(job)
    entry = machine.take()
    assert machine.redeem(entry)["do"] == "ask again"
    gather = authority.gather

    def meanwhile(*args):
        facts = gather(*args)
        w.work()
        return facts

    authority.gather = meanwhile
    try:
        assert machine.redeem(entry)["do"] == "ask again"
    finally:
        authority.gather = gather
    assert w.attempts(job)[0]["signout"] == "given" and machine.redeem(entry)["do"] == "start"
