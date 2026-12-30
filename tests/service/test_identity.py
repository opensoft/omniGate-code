"""Only identities of this test run count, and each one for its own role."""

import pytest

from omnigate.service import canonical
from omnigate.service.identity import Checker, Stranger, sign, signed, text
from testkit.issuer import Issuer


@pytest.fixture
def issuer():
    return Issuer("run-1")


@pytest.fixture
def checker(issuer):
    return Checker(issuer.run, issuer.public)


def test_a_proof_counts_for_its_run_role_and_name(issuer, checker):
    token = issuer.identity("host", "m1").token
    assert checker.token(token, "host")["name"] == "m1"
    for role, name in (("caller", None), ("host", "m2")):
        with pytest.raises(Stranger):
            checker.token(token, role, name)


def test_a_proof_of_another_run_does_not_count(issuer, checker):
    other = Issuer("run-1")  # the same name, and another key
    with pytest.raises(Stranger):
        checker.token(other.identity("host", "m1").token, "host")
    issuer.run = "run-2"
    with pytest.raises(Stranger):
        checker.token(issuer.identity("host", "m1").token, "host")


@pytest.mark.parametrize("token", [None, "", "x", "x.y", "e30.", ".", "\u00e9.\u00e9"])
def test_something_else_is_no_proof(checker, token):
    with pytest.raises(Stranger):
        checker.token(token, "host")


def test_a_changed_proof_does_not_count(issuer, checker):
    made = issuer.identity("host", "m1")
    head, _, signature = made.token.partition(".")
    changed = text(canonical.write(made.who | {"name": "m2"}))
    with pytest.raises(Stranger):
        checker.token(f"{changed}.{signature}", "host")


def test_an_answer_belongs_to_its_question(issuer, checker):
    part = issuer.identity("factory", "f")
    good = part.proof("nonce", 200, b"{}")
    checker.answer(good, "factory", "f", "nonce", 200, b"{}")
    for nonce, status, body in (("other", 200, b"{}"), ("nonce", 400, b"{}"), ("nonce", 200, b"[]")):
        with pytest.raises(Stranger):
            checker.answer(good, "factory", "f", nonce, status, body)
    with pytest.raises(Stranger):
        checker.answer(part.token, "factory", "f", "nonce", 200, b"{}")


def test_a_signature_covers_the_whole_item(issuer):
    item = {"a": 1, "b": [2, 3]}
    made = sign(issuer.key, item)
    public = bytes.fromhex(issuer.public)
    assert signed(public, {"b": [2, 3], "a": 1}, made)
    assert not signed(public, {"a": 1, "b": [3, 2]}, made)


@pytest.mark.parametrize("raw", [b'{"ring":"a","ring":"b"}', b"{", b"NaN", b'{"a":Infinity}', b"\xff"])
def test_json_that_two_readers_could_understand_differently_is_refused(raw):
    with pytest.raises(canonical.Malformed):
        canonical.read(raw)
