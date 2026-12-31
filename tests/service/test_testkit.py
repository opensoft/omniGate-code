"""The test kit itself: its parts answer as told, and nothing in the service reaches the observer."""

from pathlib import Path

import omnigate.service
import pytest

from omnigate.service.ports import Refused, Silent, Stranger
from testkit.observer import Observer
from testkit.steps import placed, running
from testkit.world import World


def test_a_fault_lasts_as_long_as_it_was_told_to(world):
    w = world()
    ask = w.service.enrollment.lease
    w.parts.enrollment.fail("lease", "silent", "lost", "stranger")
    for fault in (Silent, Silent, Stranger):
        with pytest.raises(fault):
            ask("m1")
    assert ask("m1")
    w.parts.enrollment.always("lease", "silent")
    for _ in range(3):
        with pytest.raises(Silent):
            ask("m1")
    w.parts.enrollment.heal()
    assert ask("m1")


def test_a_lost_answer_still_has_its_effect(world):
    w = world()
    w.parts.approval.fail("record", "lost")
    with pytest.raises(Silent):
        w.service.approval.ask("record", {"job": "j", "outcome": "verified", "key": "j"})
    assert w.parts.approval.outcomes["j"] == ["verified"]


def test_a_part_refuses_what_it_does_not_know(world):
    w = world()
    for ask in (lambda: w.service.approval.approval("nothing"), lambda: w.service.rings.machine("m9"), lambda: w.service.evidence.machine("m9")):
        with pytest.raises(Refused):
            ask()


def test_the_observer_counts_what_it_sees():
    seen = Observer()
    body = {"permit": {"body": {"permit": "p1"}}, "nonce": "n1"}
    seen.answer("redeem", body, 200, {"do": "ask again"})
    seen.answer("redeem", body, 200, {"do": "start", "inputs": {}})
    seen.answer("redeem", body | {"nonce": "n2"}, 200, {"do": "start", "inputs": {}})
    seen.answer("redeem", body, 409, {"reason": "used"})
    for number in (1, 2):
        seen.start("j", number, "m1", "writer", 1)
    seen.end("j", 1)
    assert seen.counts() == {
        "starts": 2, "most_starts_of_one_job": 2, "permits_that_released_input": 1, "answers_with_input": 2,
        "most_values_for_one_permit": 2, "most_running_at_once": 2, "calls_without_an_answer": 0, "calls_of_strangers": 0, "refused": {"used": 1},
    }


def test_the_service_does_not_know_the_kit():
    for file in Path(omnigate.service.__file__).parent.rglob("*.py"):
        assert "testkit" not in file.read_text(), file


def test_a_machine_starts_one_input_once(world):
    w = world()
    job, machine, entry = running(w)
    assert not machine.start(entry) and w.observer.starts[job] == 1
    _, other, unused = placed(w)
    other.close(unused)
    assert not other.start(unused)


def test_a_closed_entry_never_starts(world):
    w = world()
    _, machine, entry = placed(w)
    machine.redeem(entry)
    w.work()
    machine.close(entry)
    machine.redeem(entry)
    assert not machine.start(entry) and not w.observer.starts


def test_the_clock_moves_only_when_told(world):
    w = world()
    before = w.clock.now()
    w.work(3)
    assert w.clock.now() == before
    w.clock.pass_(61, days=1)
    assert w.clock.now() == "2026-01-06T10:01:01Z"


def test_nothing_remains_of_a_world(server):
    with World(server) as w:
        folder, name = w.folder, w.database
        assert folder.exists()
    assert not folder.exists()
    found = server.admin.execute("SELECT count(*) FROM pg_database WHERE datname = %s", [name]).fetchone()[0]
    assert found == 0
