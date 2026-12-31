"""What becomes a job, what is refused by name, and what a repeat gets."""

import json
import time
from copy import deepcopy

import pytest

from omnigate.service import canonical
from omnigate.service.admission import needs
from omnigate.service.api import answer

scenario = pytest.mark.scenario


def nothing(w):
    return not w.rows("SELECT * FROM jobs") and not w.rows("SELECT * FROM reservations")


def refusal(w, made, name=None, status=422):
    w.approve(made)
    got, said = w.submit(made)
    assert (got, said["class"]) == (status, "refused"), said
    if name:
        assert any(name in item for item in said["unsupported"]), said
    w.work()
    assert nothing(w)
    return said


@scenario("A job asks for an agent")
@pytest.mark.parametrize("name", ["agent", "model", "provider", "key_reference"])
def test_a_job_with_an_agent_is_refused(world, name):
    w = world()
    refusal(w, w.request(**{name: "x"}), name)


@scenario("A request names who runs it")
@pytest.mark.parametrize("name", ["worker", "worker_copy", "executor", "machine"])
def test_a_request_that_names_who_runs_it_is_refused(world, name):
    w = world()
    refusal(w, w.request(**{name: "x"}), name)


@scenario("A job is of another kind")
@pytest.mark.parametrize("change", [
    {"attempt": "test"}, {"sandbox": "privileged"}, {"class": "maintenance"}, {"lookup": {"records": 1}},
    {"host": "governed"}, {"host": "temporary host record"},
])
def test_other_kinds_of_job_are_refused(world, change):
    w = world()
    refusal(w, w.request(**change), next(iter(change)))


def test_another_job_type_is_refused(world):
    w = world()
    made = w.request()
    made["envelope"]["job_type"] = "governed-workflow-stage"
    refusal(w, made, "envelope.job_type")


@scenario("A job states a need that has no rule yet")
@pytest.mark.parametrize("name", ["urgency", "data_location", "hardware"])
def test_a_need_without_a_rule_is_refused(world, name):
    w = world()
    refusal(w, w.request(**{name: "x"}), name)
    refusal(w, w.request(needs={name: "x"}), f"record.needs.{name}")


@scenario("A job would change an outside service")
def test_a_change_to_an_outside_service_is_refused(world):
    w = world()
    refusal(w, w.request(outside_change={"service": "x"}), "outside_change")


@scenario("A request has an unknown version")
@pytest.mark.parametrize("where", ["request", "record"])
def test_an_unknown_version_is_refused(world, where):
    w = world()
    made = w.request()
    (made if where == "request" else made["record"])["version"] = "provisional.omnigate.request.9"
    refusal(w, made, "version=")


def test_a_credential_is_refused(world):
    w = world()
    facts = w.request()["record"]["facts"] | {"credentials": "a feed token"}
    refusal(w, w.request(facts=facts), "credentials")


@scenario("A job names no usable ring")
@pytest.mark.parametrize("ring", [None, ["alpha", "beta"], "nobody-selected"])
def test_a_job_without_one_usable_ring_is_refused(world, ring):
    w = world()
    w.parts.rings.rings["nobody-selected"] = w.parts.rings.rings["alpha"] | {"name": "nobody-selected"}
    made = w.request()
    if ring is None:
        del made["record"]["ring"]
    else:
        made["record"]["ring"] = ring
    assert "ring" in refusal(w, made)["reason"]


@scenario("The ring stands in a descriptive field")
def test_a_ring_in_a_field_that_only_describes_is_refused(world):
    w = world()
    made = w.request()
    del made["record"]["ring"]
    made["envelope"]["extensions"] = {"omnigate": {"ring": "alpha"}}
    assert "only describes" in refusal(w, made)["reason"]
    both = w.request()
    both["envelope"]["extensions"] = {"ring": "beta"}
    assert "more than once" in refusal(w, both)["reason"]


@scenario("A private job is offered to another ring")
def test_data_or_a_source_of_another_ring_is_refused(world):
    plan = {
        "rings": {
            "alpha": {"source": "source-alpha", "tenant": "tenant-alpha", "mode": "private", "data": "released"},
            "beta": {"source": "source-beta", "tenant": "tenant-beta", "mode": "open", "data": "public"},
        },
        "machines": {"m1": {"kind": "linux", "slots": 2, "rings": ["alpha", "beta"], "copies": [("writer", 1)]}},
    }
    w = world(plan)
    private = w.request()["record"]["facts"] | {"data": "private"}
    assert "not released" in refusal(w, w.request(ring="beta", facts=private))["reason"]
    assert "source" in refusal(w, w.request(ring="beta", source="source-alpha"))["reason"]
    assert "kind of work" in refusal(w, w.request(work="storage"))["reason"]
    held_back = w.request()
    w.parts.rings.unreleased.add(held_back["envelope"]["job_id"])
    assert "not released" in refusal(w, held_back)["reason"]


@scenario("The approval does not cover the request")
@pytest.mark.parametrize("change", [None, {"current": False}, {"digest": "sha256:" + "0" * 64}, {"expires": "2026-01-01T00:00:00Z"}])
def test_an_approval_that_does_not_cover_the_request(world, change):
    w = world()
    made = w.request()
    if change:
        w.approve(made, **change)
    status, said = w.submit(made, approve=False)
    assert (status, said["class"]) == (422, "refused")
    w.work()
    assert nothing(w)


@scenario("The work order changes after approval")
@pytest.mark.parametrize("change", [
    lambda r: r["order"]["actions"].append("write-file"), lambda r: r["order"]["addresses"].append("example.test"),
    lambda r: r.update(command="sha256:" + "1" * 64) or r["order"].update(command="sha256:" + "1" * 64),
])
def test_a_work_order_that_changed_after_the_approval(world, change):
    w = world()
    made = w.request()
    w.approve(made)
    change(made["record"])
    assert w.submit(made)[0] == 422
    w.work(2)
    assert nothing(w) and not w.observer.starts


def test_a_command_that_the_order_does_not_name_is_refused(world):
    w = world()
    refusal(w, w.request(command="sha256:" + "1" * 64))


def test_input_with_another_digest_is_refused(world):
    w = world()
    made = w.request()
    made["inputs"]["text"] = "something else"
    refusal(w, made)


@scenario("An agent approves its own request")
@pytest.mark.parametrize("kind", ["agent", "client"])
def test_an_agent_may_not_approve_its_own_request(world, kind):
    w = world()
    made = w.request()
    w.approve(made, by=[("robot", kind)], requester=("robot", kind))
    assert w.submit(made)[0] == 422
    assert nothing(w)
    # Another agent may, and a person may approve what this person asked for.
    for by, requester in ((("other", kind), ("robot", kind)), (("anna", "person"), ("anna", "person"))):
        made = w.request()
        w.approve(made, by=[by], requester=requester)
        assert w.submit(made)[0] == 200


@scenario("The claim cannot be confirmed")
@pytest.mark.parametrize("fault", ["silent", "lost"])
def test_nothing_is_reserved_before_the_claim(world, fault):
    w = world()
    w.parts.approval.always("claim", fault)
    made = w.request()
    assert w.submit(made)[0] == 200
    w.work(3)
    job = made["envelope"]["job_id"]
    assert not w.places() and not w.attempts(job)
    assert "claim" in w.status(job)["why"]
    w.parts.approval.heal()
    w.work()
    assert len(w.attempts(job)) == 1
    asked = [body for call, body in w.parts.approval.seen if call == "claim"]
    assert len({canonical.digest(b) for b in asked}) == 1


def test_a_job_that_another_service_claimed_ends(world):
    w = world()
    made = w.request()
    job = made["envelope"]["job_id"]
    w.parts.approval.held[job] = {"job": job, "claimant": "another", "scope": "", "digest": ""}
    w.submit(made)
    w.work(2)
    assert w.status(job)["state"] == "claimed elsewhere" and not w.places()


@scenario("One approved job is submitted twice under different IDs")
def test_one_approved_job_under_two_operation_ids(world):
    w = world()
    made = w.request()
    job = made["envelope"]["job_id"]
    assert w.submit(made)[0] == 200
    again = made | {"operation": "another-operation"}
    status, said = w.submit(again)
    assert status == 200 and said["known"] and said["job"] == job
    status, said = w.submit(made | {"operation": "third"}, who="stranger")
    assert status == 403 and "job" not in said
    w.work(3)
    assert len(w.rows("SELECT * FROM jobs")) == 1 and len(w.attempts(job)) == 1
    w.holder(job).go()
    w.work(3)
    assert w.status(job)["state"] == "verified"
    # The work is done. The same approval under one more ID starts nothing.
    status, said = w.submit(made | {"operation": "fourth"})
    assert status == 200 and said["known"] and said["job"] == job
    w.work(3)
    assert [machine.take() for machine in w.machines.values()] == [None, None]
    assert len(w.rows("SELECT * FROM jobs")) == 1 and len(w.attempts(job)) == 1
    assert w.observer.starts == {job: 1}


@scenario("The answer to a submission is lost")
def test_a_repeat_gets_the_first_receipt(world):
    w = world()
    made = w.request()
    first = w.submit(made)
    w.work()
    w.parts.approval.jobs[made["envelope"]["job_id"]]["current"] = False
    assert w.submit(made) == first
    assert len(w.rows("SELECT * FROM jobs")) == 1
    receipt = w.ask("caller", "receipt", {"operation": made["operation"]})[1]
    assert receipt["receipt"] == first[1]


def test_a_repeat_of_a_refusal_gets_the_same_refusal(world):
    w = world()
    made = w.request(agent="x")
    first = w.submit(made)
    assert first[0] == 422 and w.submit(made) == first
    assert len(w.rows("SELECT * FROM receipts")) == 1


@scenario("The content changes under one operation ID")
def test_changed_content_under_one_operation_id_conflicts(world):
    w = world()
    made = w.request()
    w.submit(made)
    other = w.request(operation=made["operation"], text="xyz")
    w.approve(other)
    status, said = w.submit(other)
    assert (status, said["class"]) == (409, "refused")
    assert len(w.rows("SELECT * FROM jobs")) == 1
    # The same operation ID in another scope belongs to somebody else.
    assert w.submit(other, who="stranger")[0] == 200


def test_the_same_job_id_with_another_digest_is_refused(world):
    w = world()
    made = w.request()
    w.submit(made)
    other = w.request(job=made["envelope"]["job_id"], text="xyz")
    w.approve(other)
    assert w.submit(other)[0] == 422
    assert len(w.rows("SELECT * FROM jobs")) == 1


def test_a_silent_approval_service_means_try_again(world):
    w = world()
    made = w.request()
    w.approve(made)
    w.parts.approval.fail("approval", "silent")
    status, said = w.submit(made)
    assert (status, said["class"]) == (503, "no effect, send again")
    assert not w.rows("SELECT * FROM receipts")
    assert w.submit(made)[0] == 200


@pytest.mark.parametrize("change", [
    lambda m: m.pop("envelope"), lambda m: m.pop("record"), lambda m: m["record"].pop("command"),
    lambda m: m["record"]["order"].pop("scope"), lambda m: m.update(inputs=[]), lambda m: m["envelope"].update(job_id="x y"),
])
def test_a_malformed_request_is_refused(world, change):
    w = world()
    made = w.request()
    change(made)
    status, said = w.submit(made, approve=False)
    assert (status, said["class"]) == (422, "refused")
    assert nothing(w)


def test_the_published_envelope_is_accepted_unchanged(world):
    """The fields of the existing envelope that this service does not read still pass."""
    w = world()
    made = deepcopy(w.request())
    made["envelope"] |= {
        "owning_scope": {"scope_kind": "layer"}, "issued_at": "2026-01-01T00:00:00Z", "customer_subject_ref": "urn:x",
        "workflow_refs": [], "worker_requirements": {"pool_id": "worker-pool-a", "capability_ids": ["fixed-command"]}, "routing_policy_ref": {},
        "approval_requirements": {}, "required_output_ids": ["r"], "trace_root_ref": {}, "stop_condition_ids": [],
    }
    assert w.submit(made)[0] == 200


@scenario("A job asks for an agent", "A request names who runs it", "A job states a need that has no rule yet")
@pytest.mark.parametrize("part, name", [
    ({"extensions": {"x": {"model": "m"}}}, "envelope.extensions.x.model"),
    ({"extensions": {"x": [{"Provider-Ref": "p"}]}}, "envelope.extensions.x.Provider-Ref"),
    ({"extensions": {"keyReference": "k"}}, "envelope.extensions.keyReference"),
    ({"extensions": {"x": {"agent_ids": []}}}, "envelope.extensions.x.agent_ids"),
    ({"extensions": {"urgency": 1}}, "envelope.extensions.urgency"),
    ({"extensions": {"data_location": "x"}}, "envelope.extensions.data_location"),
    ({"routing_policy_ref": {"machines": ["m1"]}}, "envelope.routing_policy_ref.machines"),
    ({"worker_requirements": {"pool_id": "p", "capability_ids": ["gpu"]}}, "envelope.worker_requirements.capability_ids=gpu"),
    ({"worker_requirements": {"pool_id": "p", "capability_ids": ["fixed-command"], "executor": "x"}}, "envelope.worker_requirements.executor"),
    ({"cross_layer_requirements": [{"binding_ref": {}}]}, "envelope.cross_layer_requirements"),
])
def test_a_need_in_the_envelope_is_refused_by_name(world, part, name):
    w = world()
    made = w.request()
    made["envelope"] |= part
    refusal(w, made, name)


def test_an_order_with_addresses_needs_a_network(world):
    w = world()
    made = w.request()
    made["record"]["order"]["addresses"] = ["a.test"]
    refusal(w, made)
    made["record"]["facts"]["network"] = "approved"
    w.approve(made)
    assert w.submit(made | {"operation": "another"})[0] == 200


def test_a_stranger_does_not_learn_which_jobs_have_an_approval(world):
    w = world()
    known, unknown = w.request(), w.request()
    w.approve(known)
    known["record"]["evidence"] = ["another"]
    said = [w.submit(made, who="stranger", approve=False)[1] for made in (known, unknown)]
    assert said[0] == said[1] == {"class": "refused", "reason": "no current approval covers this request"}
    why = [e["body"]["why"] for e in w.events("submission refused")]
    assert "another digest" in why[0] and "no approval for this job" in why[1]


def test_a_part_that_refuses_does_not_speak_to_the_caller(world):
    from testkit.parts import No

    w = world()

    def no(body):
        raise No("machine m1 of owner jane is away")

    w.parts.rings.ring = no
    status, said = w.submit()
    assert (status, said) == (503, {"class": "no effect, send again", "reason": "the ring cannot be checked now"})


@pytest.mark.parametrize("names", ["submitter", "issuer"])
def test_whoever_submits_or_issues_a_job_may_not_approve_it(world, names):
    w = world()
    made = w.request()
    if names == "issuer":
        made["envelope"]["issuer_principal_ref"]["principal_id"] = "robot"
    w.approve(made, by=[("robot" if names == "issuer" else "app-1", "client")], requester=("somebody", "person"))
    assert w.submit(made)[0] == 422 and nothing(w)


@pytest.mark.parametrize("text", ["a\0b", "a\ud800b"])
def test_a_character_that_cannot_be_kept_is_refused(world, text):
    import json

    w = world()
    made = w.request()
    made["inputs"]["text"] = text
    raw = json.dumps(made).encode()
    status, said = answer(w.service, "caller", "submit", w.people["caller"].token, raw)
    assert (status, said["class"]) == (422, "refused") and "not usable JSON" in said["reason"]


def test_a_claim_that_is_confirmed_after_a_stop_gets_its_outcome(world):
    w = world()
    w.parts.approval.always("claim", "lost")
    made = w.request()
    job = made["envelope"]["job_id"]
    w.submit(made)
    w.work()
    assert w.stop(job)[1]["state"] == "stopped"
    w.parts.approval.heal()
    w.work(2)
    assert w.parts.approval.outcomes == {job: ["stopped"]} and w.status(job)["outcome"]["recorded"]


# A new approval


def held(w, job):
    """Lead a job to a held attempt: its input was released, and then nothing was heard."""
    machine = w.holder(job)
    entry = machine.take()
    machine.redeem(entry)
    w.work()
    machine.redeem(entry)
    w.wait(days=1)
    assert w.status(job)["state"] == "held"
    w.health()
    return machine, entry


def approve_again(w, job, operation):
    made = w.requests[job]
    w.approve(made)
    return w.submit(made | {"operation": operation})


@scenario("A new approval arrives while an attempt is held")
def test_a_new_approval_is_refused_while_an_attempt_is_held(world):
    w = world()
    job = w.job()
    held(w, job)
    status, said = approve_again(w, job, "new-1")
    assert (status, said["class"]) == (422, "refused")
    w.work(2)
    assert len(w.rows("SELECT * FROM jobs")) == 1 and len(w.attempts(job)) == 1


@scenario("A new approval arrives after a decision", "A decision closes a redeemed attempt")
def test_a_new_approval_after_a_decision_allows_one_more_attempt(world):
    w = world()
    job = w.job()
    held(w, job)
    assert w.decide("attempt", job=job, number=1, again=True, reason="lost")[0] == 200
    w.work(2)
    assert len(w.attempts(job)) == 1, "nothing may start under the earlier approval"
    status, said = approve_again(w, job, "new-1")
    assert status == 200 and said["new_approval"]
    w.work(2)
    assert [a["number"] for a in w.attempts(job)] == [1, 2]
    assert len(w.rows("SELECT * FROM jobs")) == 1


def test_a_new_approval_for_an_ended_job_is_refused(world):
    w = world()
    job = w.job()
    w.stop(job)
    assert approve_again(w, job, "new-1")[0] == 422
    w.work(2)
    assert len(w.attempts(job)) == 1 and w.attempts(job)[0]["state"] == "closed"


def test_a_long_name_keeps_nobody_waiting():
    before = time.process_time()
    assert needs({"_id" * 50_000 + "x": 1, "machine" + "_id" * 50_000: 1}, "envelope") == ["envelope.machine" + "_id" * 50_000]
    assert time.process_time() - before < 2


ODD = [None, True, 5, 1.5, "x", [], [5], [["x"]], {}, {"a": 1}, {"a": {"b": [None]}}]


def places(item, path=()):
    """Every place in a request, from the outside in."""
    yield path
    inner = item.items() if isinstance(item, dict) else enumerate(item) if isinstance(item, list) else ()
    for name, value in inner:
        yield from places(value, (*path, name))


def test_no_form_of_a_request_makes_the_service_fail(world):
    w = world()
    whole = w.request()
    whole["envelope"] |= {"worker_requirements": {"capability_ids": ["fixed-command"]}, "extensions": {"a": [{"b": 1}]}}
    token, found, number = w.people["caller"].token, [], 0
    for path in list(places(whole))[1:]:
        for odd in ODD:
            number += 1
            made = deepcopy(whole) | {"operation": f"form-{number}"}
            inside = made
            for step in path[:-1]:
                inside = inside[step]
            inside[path[-1]] = odd
            status, said = answer(w.service, "caller", "submit", token, json.dumps(made).encode())
            if status == 500:
                found.append((path, odd, said))
    assert number > 400 and not found
