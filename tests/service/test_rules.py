"""The trial: may the service take its ring decisions from the ring rules as they are?"""

import pytest

from omnigate.service import authority, rules

from .shared_steps import steps


@pytest.fixture(scope="module")
def asked():
    return list(steps())


def test_every_shared_step_gets_the_same_decision_from_translated_records(asked):
    assert len(asked) == 58
    assert [name for name, _, got, wanted in asked if got != wanted] == []


def test_the_shared_steps_cover_every_operation_and_outcome(asked):
    outcomes = {wanted for _, _, _, wanted in asked}
    for reason in ("reserved", "dispatched", "delivered", "accepted", "terminated", "reclaimed"):
        assert ("allow", reason) in outcomes
    assert {"deny", "wait"} < {outcome for outcome, _ in outcomes}


@pytest.mark.parametrize("field, value", [("source", "nobody"), ("profile", "nothing"), ("charge", [0, 0, 0, 1])])
def test_a_wrong_translation_would_be_noticed(monkeypatch, field, value):
    right = rules.attempt
    monkeypatch.setattr(rules, "attempt", lambda record: right(record) | {field: value})
    assert any(got != wanted for _, _, got, wanted in steps())


def test_two_reservations_with_different_owners_hold_in_one_transaction(world):
    """One question for each owner, and both places or none in the records."""
    plan = {
        "machines": {
            "m1": {"kind": "linux", "slots": 1, "rings": ["alpha"], "copies": [("writer", 1)], "owner": "olive"},
            "m2": {"kind": "linux", "slots": 1, "rings": ["alpha"], "copies": [("writer", 2)], "owner": "oscar"},
        }
    }
    w = world(plan)
    made = w.request()
    w.approve(made)
    job = {"job": made["envelope"]["job_id"], "request": made, "digest": "", "ring": "alpha", "level": 1}

    def reserve(tx, machine, turn="first"):
        facts = authority.gather(w.service, job, machine, "alpha", "text-worker")
        record = authority.as_attempt(w.service, job, 1, machine, "text-worker", facts.approval)
        record["name"] += machine + turn
        said = authority.as_rules(facts, w.machines[machine].report | {"copies": []})
        gates = authority.gates(w.service, facts)
        decision = rules.ask("reserve", tx.at, record, said, authority.holds(tx, machine), gates)
        if not decision.granted:
            raise LookupError(decision.reason)
        tx.add(
            "reservations", job=record["name"], number=1, machine=machine, record={"attempt": record},
            charge=[a + b for a, b in zip(record["charge"], record["overhead"])], status="reserved", revision=1,
            until=rules.deadline(said, record, gates),
        )

    with w.service.store.change() as tx:
        reserve(tx, "m1")
        reserve(tx, "m2")
    assert [p["machine"] for p in w.places()] == ["m1", "m2"]
    # One place on each machine is all there is. The second owner's refusal undoes the first.
    with w.service.store.change() as tx:
        tx.conn.execute("UPDATE reservations SET released = 1, how = 'test' WHERE machine = 'm1'")
    with pytest.raises(LookupError, match="capacity_exhausted"), w.service.store.change() as tx:
        reserve(tx, "m1", "second")
        reserve(tx, "m2", "second")
    assert [p["machine"] for p in w.places()] == ["m2"]


def test_the_machine_name_stands_in_the_worker_field():
    record = {
        "job": "j", "name": "j:1", "ring": "a", "machine": "m1", "source": "s", "tenant": None, "profile": "p",
        "data": "public", "expires": "2026-01-01T00:00:00Z", "charge": [1, 1, 1, 1], "overhead": [0, 0, 0, 0], "size": 0,
    }
    assert rules.attempt(record)["worker"] == "m1"
