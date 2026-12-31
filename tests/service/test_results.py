"""A result counts only after every check and the domain's own answer."""

import pytest

from omnigate.service import canonical
from testkit.steps import lost, placed, running, signed_out
from testkit.world import executor

scenario = pytest.mark.scenario
OTHER = "sha256:" + "0" * 64


def attempt(w, job):
    return w.attempts(job)[-1]


def results(w, job):
    return [(r["state"], r["reason"]) for r in w.rows("SELECT * FROM results WHERE job = %s ORDER BY id", job)]


def finish(w, machine, entry, **changes):
    machine.work(entry, **changes)
    said = machine.report_result(entry)
    machine.report_end(entry)
    w.work(2)
    return said


def test_a_failed_command_is_a_verified_result_too(world):
    w = world()
    job, machine, entry = running(w)
    w.parts.domain.answer = "confirmed"
    finish(w, machine, entry, exit=3)
    said = w.status(job)
    assert (said["state"], said["outcome"]["exit"]) == ("verified", 3)


@scenario("A closed attempt reports a result")
def test_a_result_for_a_closed_attempt(world):
    w = world()
    job, machine, entry = lost(w)
    w.decide("attempt", job=job, number=1, again=True, reason="lost")
    w.health()
    w.approve(w.requests[job])
    w.submit(w.requests[job] | {"operation": "again"})
    w.work()
    before = w.attempts(job), w.places()
    machine.work(entry)
    assert machine.report_result(entry)["result"] == "recorded"
    w.work(2)
    assert (w.attempts(job), w.places()) == before and len(before[0]) == 2
    assert results(w, job) == [("recorded", "the attempt is closed")]


@scenario("A result names another worker copy or executor")
@pytest.mark.parametrize("change", [{"worker": "other"}, {"copy": 9}, {"executor": executor("x")}, {"binding": 7}])
def test_a_result_with_another_choice(world, change):
    w = world()
    job, machine, entry = running(w)
    assert finish(w, machine, entry, choice=entry["choice"] | change)["result"] == "refused"
    assert attempt(w, job)["state"] == "held" and not w.status(job)["outcome"]["verified"]


@pytest.mark.parametrize("change", [
    {"source": "other"}, {"ring": "beta"}, {"profile": "other"}, {"actions": ["read-input", "write"]}, {"addresses": ["a.test"]},
    {"scope": "other"}, {"command": OTHER}, {"inputs": {}}, {"inputs": {"text": OTHER}},
])
def test_a_result_that_differs_from_the_order(world, change):
    w = world()
    job, machine, entry = running(w)
    assert finish(w, machine, entry, **change)["result"] == "refused"
    assert attempt(w, job)["state"] == "held" and not w.parts.domain.calls["check"]


@scenario("Evidence is missing")
@pytest.mark.parametrize("change", [{"evidence": {}}, {"output": {"digest": OTHER, "content": "cba"}}, {"inputs": {"text": OTHER}}])
def test_missing_evidence_or_a_wrong_digest(world, change):
    w = world()
    job, machine, entry = running(w)
    finish(w, machine, entry, **change)
    assert attempt(w, job)["state"] == "held" and results(w, job)[0][0] == "refused"


@scenario("Ring membership ended before the result")
@pytest.mark.parametrize("change", [lambda m: m.clear(), lambda m: m["alpha"].update(status="left"), lambda m: m["alpha"].update(affiliated=False)])
def test_membership_ends_before_the_result(world, change):
    w = world()
    job, machine, entry = running(w)
    change(w.parts.rings.machines[machine.name]["memberships"])
    assert finish(w, machine, entry)["result"] == "refused"
    assert attempt(w, job)["state"] == "held"


@scenario("The responsible domain has not checked the result")
def test_the_domain_has_not_answered(world):
    w = world()
    w.parts.domain.always("check", "silent")
    job, machine, entry = running(w)
    finish(w, machine, entry)
    assert len(w.events("place released", job)) == 1 and attempt(w, job)["state"] == "held"
    assert not w.status(job)["outcome"]["verified"]
    w.parts.domain.heal()
    w.work()
    assert w.status(job)["state"] == "verified" and len(w.events("place released", job)) == 1


@scenario("The responsible domain rejects the result")
def test_the_domain_rejects_the_result(world):
    w = world()
    job, machine, entry = running(w)
    wrong = "not the reversed text"
    finish(w, machine, entry, output={"digest": canonical.digest(wrong), "content": wrong})
    assert results(w, job) == [("refused", "the responsible domain rejected it")]
    assert attempt(w, job)["state"] == "held"
    w.parts.domain.answer = "confirmed"
    w.work(3)
    assert attempt(w, job)["state"] == "held"


@scenario("Authority ends while the domain checks")
@pytest.mark.parametrize("name", ["lease", "approval"])
def test_authority_ends_while_the_domain_checks(world, name):
    w = world()
    w.parts.domain.always("check", "silent")
    job, machine, entry = running(w)
    finish(w, machine, entry)
    if name == "lease":
        w.parts.enrollment.leases[machine.name]["current"] = False
    else:
        w.parts.approval.jobs[job]["current"] = False
    w.parts.domain.heal()
    w.work(3)
    assert attempt(w, job)["state"] == "held" and not w.status(job)["outcome"]["verified"]
    assert w.decide("attempt", job=job, number=1, again=False, reason="too late")[0] == 200


@scenario("The measured use is incomplete")
def test_a_missing_measurement_is_marked(world):
    w = world()
    job, machine, entry = running(w)
    finish(w, machine, entry, used={"seconds": 3})
    (found,) = w.ask("caller", "evidence", {"job": job})[1]["results"]
    assert found["used"] == {"seconds": 3} and found["not_measured"] == ["cpu_ms", "peak_memory"]
    assert w.status(job)["state"] == "verified"


def test_a_repeated_or_conflicting_result_is_only_recorded(world):
    w = world()
    w.parts.domain.always("check", "silent")
    job, machine, entry = running(w)
    machine.work(entry)
    machine.report_result(entry)
    machine.report_result(entry)
    machine.report_result(entry, exit=9)
    assert [r[0] for r in results(w, job)] == ["waiting", "recorded", "recorded"]
    assert "repeats" in results(w, job)[1][1] and "conflicts" in results(w, job)[2][1]
    w.parts.domain.heal()
    w.work()
    assert w.status(job)["outcome"]["exit"] == 0


def test_a_result_without_a_release_is_refused(world):
    w = world()
    job, machine, entry = signed_out(w)
    entry["input"] = {"inputs": {"text": "abc"}, "order": w.requests[job]["record"]["order"], "command": w.requests[job]["record"]["command"]}
    entry["input"] |= {name: w.requests[job]["record"][name] for name in ("source", "evidence")}
    machine.work(entry)
    assert machine.report_result(entry)["result"] == "refused"


def test_a_result_of_another_machine_is_only_recorded(world):
    w = world()
    job, machine, entry = running(w)
    machine.work(entry)
    other = next(m for m in w.machines.values() if m is not machine)
    assert other.call("result", entry["result"])[1]["result"] == "recorded"
    assert attempt(w, job)["state"] == "open"


# The three facts and the factory's report


@scenario("The approval service has not confirmed")
def test_a_verified_outcome_that_is_not_recorded(world):
    w = world()
    w.parts.approval.always("record", "silent")
    job, machine, entry = running(w)
    finish(w, machine, entry)
    said = w.status(job)["outcome"]
    assert (said["verified"], said["recorded"], said["use_approved"]) == (True, False, None)
    w.parts.approval.heal()
    w.work()
    assert w.status(job)["outcome"]["recorded"] and w.parts.approval.outcomes[job] == ["verified"]


@scenario("The report of an ended attempt is lost")
def test_the_report_to_the_factory_is_repeated(world):
    w = world()
    w.parts.factory.always("report_end", "lost")
    job, machine, entry = running(w)
    finish(w, machine, entry)
    w.work(3)
    reports = w.parts.factory.reports
    assert len(reports) >= 3 and len({canonical.digest(r) for r in reports}) == 1
    w.parts.factory.heal()
    w.work(2)
    assert w.parts.factory.signed_in[job, 1] == 1
    done = len(reports)
    w.work(2)
    assert len(reports) == done


@scenario("The owning domain has not approved the use")
def test_the_three_facts_stand_one_by_one(world):
    w = world()
    job, machine, entry = running(w)
    finish(w, machine, entry)
    assert w.status(job)["outcome"] == {"verified": True, "exit": 0, "recorded": True, "use_approved": None}
    w.parts.domain.approve = False
    w.work()
    assert w.status(job)["outcome"] == {"verified": True, "exit": 0, "recorded": True, "use_approved": False}


@scenario("A worker copy returns something that it learned")
def test_a_proposal_is_counted_and_not_kept(world):
    w = world()
    job, machine, entry = running(w)
    machine.work(entry)
    machine.report_result(entry, proposals=[{"lesson": "a-secret-lesson"}])
    machine.report_end(entry)
    w.work(2)
    assert w.events("proposal came", job)[0]["body"] == {"count": 1}
    for table in ("results", "events", "messages", "receipts"):
        assert not [r for r in w.rows(f"SELECT * FROM {table}") if "a-secret-lesson" in str(r)]
    assert w.parts.factory.reports[-1]["proposals"] == []
    assert w.status(job)["state"] == "verified"


def test_a_start_is_reported_once(world):
    w = world()
    job, machine, entry = running(w)
    first = attempt(w, job)["started"]
    w.clock.pass_(30)
    machine.report_start(entry)
    assert attempt(w, job)["started"] == first
    other, machine, entry = placed(w)
    machine.report_start(entry)
    assert attempt(w, other)["started"] is None and w.events("start without a release", other)


def test_a_result_that_cannot_be_kept_is_refused_and_noted(world):
    w = world()
    job, machine, entry = running(w)
    machine.work(entry)
    entry["result"]["output"]["content"] = "a\0b"
    said = machine.report_result(entry)
    assert said["class"] == "refused" and "NUL" in said["reason"]
    assert w.events("unusable request")[0]["who"] == machine.name and attempt(w, job)["state"] == "open"
    text = "a b"
    entry["result"]["output"] = {"digest": canonical.digest(text)}
    said = machine.report_result(entry)
    assert (said["class"], said["field"]) == ("refused", "result.output.content"), "nobody could check that digest"
    entry["result"]["output"]["content"] = text
    assert machine.report_result(entry)["result"] == "waiting"


def test_a_part_that_never_answers_about_one_job_does_not_keep_the_others(world):
    w = world()
    first, m1, one = running(w)
    second, m2, two = running(w)
    real = w.parts.domain.check
    w.parts.domain.check = lambda body: {"state": "what?"} if body["job"] == first else real(body)
    for machine, entry in ((m1, one), (m2, two)):
        finish(w, machine, entry)
    w.work(2)
    assert w.status(first)["state"] == "held" and w.status(second)["state"] == "verified"
    del w.parts.domain.check
    w.work(2)
    assert w.status(first)["state"] == "verified"


def test_a_result_under_a_profile_that_is_no_longer_qualified(world):
    w = world()
    job, machine, entry = running(w)
    w.parts.factory.profiles["text-worker"].update(qualified=False)
    assert finish(w, machine, entry)["result"] == "refused"
    assert attempt(w, job)["state"] == "held" and "qualified" in results(w, job)[0][1]


def test_the_records_say_who_is_waited_for(world):
    w = world()
    job, machine, entry = running(w)
    machine.health(online=False)
    finish(w, machine, entry)
    assert attempt(w, job)["held"].startswith("the ring rules ask to wait")
    machine.health()
    w.work(2)
    assert w.status(job)["state"] == "verified"
