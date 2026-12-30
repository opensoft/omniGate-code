"""The other parts are asked over HTTP, and only a signed answer to this question counts."""

import pytest

from omnigate.service.identity import Stranger
from omnigate.service.ports import Refused, Silent


@pytest.fixture
def w(world):
    return world()


def test_an_answer_is_used(w):
    assert w.service.enrollment.lease("m1")["machine"] == "m1"


@pytest.mark.parametrize("fault, raised", [("silent", Silent), ("lost", Silent), ("stranger", Stranger)])
def test_a_failing_part_gives_no_answer(w, fault, raised):
    w.parts.enrollment.fail("lease", fault)
    with pytest.raises(raised):
        w.service.enrollment.lease("m1")
    assert w.service.enrollment.lease("m1")


def test_a_refusal_is_an_answer(w):
    with pytest.raises(Refused, match="no such machine"):
        w.service.enrollment.lease("m9")


@pytest.mark.parametrize("change", [lambda a: a.pop("current"), lambda a: a.update(expires="soon"), lambda a: a.update(current="yes")])
def test_an_answer_in_another_form_is_no_answer(w, change):
    change(w.parts.enrollment.leases["m1"])
    with pytest.raises(Silent, match="no usable answer"):
        w.service.enrollment.lease("m1")


def test_a_slow_part_is_silent(world):
    w = world({"limits": {"answer_milliseconds": 50}})
    w.parts.enrollment.fail("lease", 0.2)
    with pytest.raises(Silent):
        w.service.enrollment.lease("m1")


def test_a_repeated_question_is_a_new_question(w):
    """An answer that was recorded before does not fit the next one-time value."""
    kept = []
    real = w.service.checker.answer
    w.service.checker.answer = lambda *args: kept.append(args) or real(*args)
    w.service.enrollment.lease("m1")
    w.service.enrollment.lease("m1")
    (header, *_), (_, role, name, nonce, status, body) = kept
    with pytest.raises(Stranger):
        real(header, role, name, nonce, status, body)
