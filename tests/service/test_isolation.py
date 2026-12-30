"""The service sets the level itself, from the facts of the job."""

from itertools import product

import pytest

from omnigate.service import isolation

scenario = pytest.mark.scenario
FACTS = {"rights": "user", "code": "own", "data": "released", "network": "none", "credentials": "none"}


def expected(rights, code, data, network):
    """The approved rules, written down a second time in other words."""
    if data in ("restricted", "patient", "secret") or network == "open":
        return 3
    if rights == "user":
        return 1
    return 2 if data == "public" and code in ("own", "approved package") else 3


def test_every_combination_of_facts():
    every = product(isolation.RIGHTS, isolation.CODE, isolation.DATA, isolation.NETWORK)
    for rights, code, data, network in every:
        facts = {"rights": rights, "code": code, "data": data, "network": network, "credentials": "none"}
        assert isolation.level(facts) == expected(rights, code, data, network), facts


@pytest.mark.parametrize("name", FACTS)
@pytest.mark.parametrize("value", [None, "something new"])
def test_a_missing_or_unknown_fact_gives_no_level(name, value):
    if name == "credentials" and value:
        return
    assert isolation.level(FACTS | {name: value}) is None
    assert isolation.missing(FACTS | {name: value}) == [name]


@scenario("A request claims a lower level")
@pytest.mark.parametrize("change", [{"rights": "administrator"}, {"data": "patient"}, {"network": "open"}])
def test_a_claimed_level_does_not_count(world, change):
    w = world()
    status, said = w.submit(facts=FACTS | change, level=1)
    assert status == 422 and said["class"] == "refused"
    assert said["unsupported"][0].startswith("isolation level")
    w.work()
    assert not w.places() and not w.rows("SELECT * FROM jobs")


@scenario("A fact is missing")
def test_a_job_waits_for_a_missing_fact(world):
    w = world()
    facts = {k: v for k, v in FACTS.items() if k != "code"}
    made = w.request(facts=facts)
    assert w.submit(made)[0] == 200
    w.work(3)
    job = made["envelope"]["job_id"]
    assert not w.attempts(job) and not w.places()
    waiting = w.operator("look")[1]["waiting"]
    assert waiting == [{"job": job, "why": "the Foundry owner decides its isolation level"}]


def decide(w, job, level, name="foundry-owner", kind="person", digest=None):
    digest = digest or w.rows("SELECT digest FROM jobs WHERE job = %s", job)[0]["digest"]
    return w.decide("level", name=name, kind=kind, job=job, digest=digest, level=level)


@scenario("The Foundry owner decides a level")
def test_level_one_lets_only_this_job_go(world):
    w = world()
    facts = {k: v for k, v in FACTS.items() if k != "code"}
    first, second = (w.request(facts=facts) for _ in range(2))
    for made in (first, second):
        w.submit(made)
    one, two = (m["envelope"]["job_id"] for m in (first, second))
    assert decide(w, one, 1)[0] == 200
    w.work()
    assert len(w.attempts(one)) == 1 and not w.attempts(two)
    assert w.events("level decided", one)[0]["who"] == "foundry-owner"


@scenario("The Foundry owner decides a higher level")
@pytest.mark.parametrize("level", [2, 3])
def test_a_higher_level_ends_the_job(world, level):
    w = world()
    made = w.request(facts={})
    w.submit(made)
    job = made["envelope"]["job_id"]
    assert decide(w, job, level)[0] == 200
    w.work(2)
    assert w.status(job)["state"] == "unsupported" and not w.attempts(job) and not w.places()


@pytest.mark.parametrize("change, status", [
    ({"name": "anna"}, 403), ({"kind": "agent"}, 403), ({"digest": "sha256:" + "0" * 64}, 422),
])
def test_only_the_owner_decides_and_only_for_one_digest(world, change, status):
    w = world()
    made = w.request(facts={})
    w.submit(made)
    job = made["envelope"]["job_id"]
    assert decide(w, job, 1, **change)[0] == status
    w.work()
    assert not w.attempts(job)


def test_a_waiting_job_can_be_stopped(world):
    w = world()
    made = w.request(facts={})
    w.submit(made)
    job = made["envelope"]["job_id"]
    assert w.stop(job)[1]["state"] == "stopped"
    assert decide(w, job, 1)[0] == 422


@scenario("The Foundry owner decides a level")
@pytest.mark.parametrize("name", list(FACTS))
def test_level_one_places_a_job_whatever_was_missing(world, name):
    w = world()
    made = w.request(facts={k: v for k, v in FACTS.items() if k != name})
    w.submit(made)
    job = made["envelope"]["job_id"]
    assert decide(w, job, 1)[0] == 200
    w.work()
    assert len(w.attempts(job)) == 1


@pytest.mark.parametrize("name", ["data", "network"])
def test_a_missing_fact_counts_as_the_strictest_of_level_one(world, name):
    w = world()
    if name == "data":
        w.parts.rings.rings["alpha"]["mode"] = "community"
    else:
        for row in w.parts.evidence.machines.values():
            row["escape"]["networks"] = ["none"]
    made = w.request(facts={k: v for k, v in FACTS.items() if k != name})
    w.submit(made)
    job = made["envelope"]["job_id"]
    decide(w, job, 1)
    w.work(2)
    assert not w.attempts(job)
