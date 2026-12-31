"""Another program can check everything that the service sends, without any code of omniGate."""

import json
import shutil
import socket
import subprocess

import psycopg
import pytest

from omnigate.service import api, canonical, formats, identity
from testkit import examples
from testkit.steps import placed, released, running, signed_out
from testkit.world import executor

scenario = pytest.mark.scenario
SIGNED = ("permit.json", "worker-record.json", "host-proof.json")
CHANGES = examples.FOLDER.parents[1] / "CHANGES.md"


def read(name):
    return json.loads((examples.FOLDER / name).read_text())


def check(folder):
    """The checker in another language. It gets the examples and nothing else."""
    done = subprocess.run(
        ["node", str(examples.FOLDER / "check.mjs"), str(folder)], capture_output=True, text=True, cwd="/", timeout=60,
    )
    assert done.stdout, done.stderr
    return done.returncode, json.loads(done.stdout)


@scenario("Another program reads a permit")
def test_another_program_accepts_each_example_and_refuses_each_changed_one():
    code, said = check(examples.FOLDER)
    assert (code, said["wrong"]) == (0, [])
    assert said["count"]["accepted"] == len(SIGNED)
    assert said["count"]["refused"] == sum(len(read(name)["changed"]) for name in SIGNED) + len(read("unreadable.json")) >= 18
    assert said["count"]["inputs"] >= 1


def spoil(folder, name, change):
    path = folder / name
    made = json.loads(path.read_text())
    change(made)
    path.write_text(json.dumps(made))


@pytest.mark.parametrize("name, change", [
    ("permit.json", lambda m: m["message"]["body"].update(machine="m2")),
    ("permit.json", lambda m: m["changed"].append({"what": "nothing", "message": m["message"]})),
    ("worker-record.json", lambda m: m.update(signed_by="stranger")),
    ("canonical.json", lambda m: m[0].update(digest=canonical.digest("x"))),
    ("answers.json", lambda m: [a["answer"]["inputs"].update(text="x") for a in m if "inputs" in a["answer"]]),
    ("command.json", lambda m: m["value"].update(output="other.txt")),
    ("answers.json", lambda m: [a["answer"].pop("inputs", None) or a["answer"].pop("do", None) for a in m]),
    ("answers.json", lambda m: [a["answer"]["inputs"].clear() for a in m if "inputs" in a["answer"]]),
    ("permit.json", lambda m: m["message"].update(signature=m["message"]["signature"] + "==")),
    ("host-proof.json", lambda m: m["sent"].update(nonce="n-other")),
    ("unreadable.json", lambda m: m.append({"what": "nothing", "bytes": "{}"})),
    ("wire.json", lambda m: m["request"]["headers"].update(Authorization="Token x")),
    ("wire.json", lambda m: m["request"]["headers"].update({"Content-Length": "7"})),
], ids=[
    "another machine", "nothing changed", "another key", "another digest", "another input", "another command", "no input at all",
    "an empty input", "a padded signature", "another proof is sent", "a usable text", "another way to prove who calls", "another length",
])
def test_the_checker_can_fail(tmp_path, name, change):
    shutil.copytree(examples.FOLDER, tmp_path / "e")
    spoil(tmp_path / "e", name, change)
    code, said = check(tmp_path / "e")
    assert code == 1 and said["wrong"]


def test_the_service_itself_makes_the_same_bytes():
    """`python -m testkit.examples` writes the files again."""
    for name, value in examples.files().items():
        assert (examples.FOLDER / name).read_text() == examples.written(value), name


def test_the_service_itself_judges_the_signatures_the_same_way():
    keys = read("keys.json")
    for name in SIGNED:
        row = read(name)
        key = bytes.fromhex(keys[row["signed_by"]])
        assert identity.signed(key, row["message"]["body"], row["message"]["signature"])
        for one in row["changed"]:
            assert not identity.signed(key, one["message"]["body"], one["message"]["signature"]), one["what"]


def test_a_change_of_the_examples_is_named_in_the_list_of_changes():
    first = next(line for line in CHANGES.read_text().splitlines() if line.startswith("## "))
    assert first == f"## {examples.digest()}"


def test_each_example_has_its_published_format():
    calls, answers = read("calls.json"), read("answers.json")
    for row in calls:
        operation, call = row["operation"], row["value"]["call"]
        assert formats.problem("host-call", row["value"]) is None
        assert formats.problem("host", {operation: call}) is None, operation
    for row in answers:
        assert formats.problem("host-answers", {row["operation"]: row["answer"]}) is None, row
    assert formats.problem("machine", read("machine.json")) is None
    assert formats.problem("command", read("command.json")["value"]) is None
    for name in ("permit", "worker-record"):
        assert formats.problem(name, read(f"{name}.json")["message"]) is None
    assert formats.problem("host-proof", read("host-proof.json")["sent"]) is None
    known = set(formats.schema("host").schema["properties"])
    assert {row["operation"] for row in calls} == {row["operation"] for row in answers} == known


def test_the_examples_hold_what_languages_write_differently():
    found = "".join(row["bytes"] for row in read("canonical.json"))
    said = next(a["answer"]["inputs"]["text"] for a in read("answers.json") if "inputs" in a["answer"])
    for text in (found, said):
        assert any(ord(c) > 0xFFFF for c in text) and "\u2028" in text and "\u0301" in text
    assert "\\u0001" in found and "\x01" in said


def test_a_real_permit_has_the_same_names_as_the_example(world):
    from testkit.steps import released

    w = world()
    _, _, entry = released(w)
    assert set(entry["permit"]["body"]) == set(read("permit.json")["message"]["body"])
    assert set(entry["input"]["worker_record"]["body"]) == set(read("worker-record.json")["message"]["body"])
    start = next(a["answer"] for a in read("answers.json") if a["answer"].get("do") == "start")
    assert set(entry["input"]) == set(start)


@pytest.mark.parametrize("what", examples.UNREADABLE)
def test_the_service_reads_no_text_that_two_programs_could_read_differently(what):
    with pytest.raises(canonical.Malformed):
        canonical.read(examples.UNREADABLE[what].encode())


def shape(operation, status, said):
    """Everything in an answer but its own values: the names, the orders and the reasons."""
    words = ("class", "do", "reason", "result", "proof", "later", "choice_at_fault", "choices_left", "out_of_service", "send", "field")
    rows = sorted({(row["do"], row.get("reason")) for row in said.get("attempts", [])}, key=str)
    start = said.get("start", {})
    return operation, status, tuple(sorted(said)), tuple(said.get(word) for word in words), (start.get("do"), start.get("reason")), tuple(rows)


def test_the_service_gives_each_example_answer(world, monkeypatch):
    """The examples are written by hand. Here a real service has to say the same, word by word."""
    seen = set()

    def watched(plan=None):
        w = world(plan)
        real = w.fitting
        w.fitting = lambda operation, status, said: seen.add(shape(operation, status, said)) or real(operation, status, said)
        w.health()
        return w

    def raw(w, machine, operation, text):
        w.fitting(operation, *api.answer(w.service, "host", operation, machine.token, text))

    # From the launch to the recorded result
    w = watched()
    w.machines["m1"].next()
    job, machine, entry = placed(w)
    machine.redeem(entry, machine.choose(entry) | {"copy": 9})
    w.operator("freeze")
    machine.redeem(entry)
    w.operator("unfreeze")
    machine.redeem(entry)
    w.work()
    machine.redeem(entry, proof=machine.proof(entry["permit"], entry["nonce"]) | {"signature": "A" * 86})
    machine.redeem(entry)
    machine.give_back(entry, proof=machine.never())
    machine.health()
    assert machine.start(entry)
    machine.redeem(entry)
    machine.report_start(entry)
    machine.work(entry)
    machine.report_result(entry)
    machine.report_result(entry)
    machine.report_end(entry, machine.close(entry) | {"journal_closed": False})
    machine.report_end(entry)
    w.work(2)

    # Refused, stopped, too late
    job, machine, entry = running(w)
    machine.work(entry, scope="another")
    machine.report_result(entry, proof=machine.close(entry))
    w = watched()
    job, machine, entry = released(w)
    w.stop(job)
    assert not machine.start(entry)
    machine.report_end(entry)
    w = watched()
    job, machine, entry = running(w)
    w.clock.pass_(7200)
    machine.health()
    machine.report_end(entry)

    # Calls that are at fault, or that the service cannot carry out
    machine.call("health", {"attempts": []})
    raw(w, machine, "health", b'{"marks":1,"marks":1}')
    raw(w, w.issuer.identity("host", "m9"), "health", b"{}")

    def broken(*said):
        raise psycopg.OperationalError("the connection is gone")

    with monkeypatch.context() as patch:
        for operation, call in (("permit", {"job": job, "number": 1}), ("ended", {"attempt": {"job": job, "number": 1}, "proof": machine.never()})):
            patch.setitem(api.WAYS["host"], operation, broken)
            machine.call(operation, call)

    # No choice is left
    w = watched({"limits": {"choices": 1}})
    _, machine, entry = placed(w)
    machine.redeem(entry, machine.choose(entry, executor=executor("x")))
    machine.redeem(entry, machine.choose(entry))
    machine.give_back(entry)

    # Out of service
    w = watched()
    job, machine, entry = placed(w)
    assert w.operator("out", machine=machine.name, why="a test")[0] == 200
    machine.fetch(job, 1)
    machine.health()

    # A recovery, and the three journal marks that a machine can hear
    w = watched()
    saved = w.backup()
    w.job()
    w.restore(saved)
    machine, other = w.machines.values()
    machine.health()
    machine.call("ended", {"attempt": {"job": "job-gone", "number": 1}, "proof": machine.ended()})
    machine.send_journal()
    entry = other.entry("job-gone", 1, "alpha", "text-worker")
    entry["proof"] = other.ended()
    other.send_journal()
    machine.tell("next", {}, machine.marks[-1], canonical.digest("another line"))
    w = world(start=False)
    machine, other = w.machines.values()
    real = w.fitting
    w.fitting = lambda operation, status, said: seen.add(shape(operation, status, said)) or real(operation, status, said)
    w.start()
    machine.tell("next", {}, machine.marks[-1], canonical.digest("another line"))
    other.send("journal", {"call": {"lost": True}})
    other.tell("next", {}, other.marks[-1], None)

    never = [one for one in (shape(row["operation"], row["status"], row["answer"]) for row in read("answers.json")) if one not in seen]
    assert not never, "\n".join(str(one) for one in [*never, "instead of", *sorted(seen, key=str)] if one[0] in {n[0] for n in never} or one == "instead of")
    # What the guide says about a redemption: each answer has an order, or says why it can have none.
    for operation, _, names, (kind, do, reason, *_), *_ in seen:
        if operation == "redeem":
            assert do or kind in ("other journal mark", "no effect, send again", "unknown effect") or "malformed" in names, reason


def spoken(port, request):
    """One request with exactly these headers, and nothing that a library would add."""
    head = [f"{request['method']} {request['path']} HTTP/1.1", *(f"{k}: {v}" for k, v in request["headers"].items() if v is not None)]
    with socket.create_connection(("127.0.0.1", port), timeout=20) as conn:
        conn.sendall("\r\n".join([*head, "", ""]).encode() + request["body"].encode())
        answer = b"".join(iter(lambda: conn.recv(65536), b""))
    head, _, body = answer.partition(b"\r\n\r\n")
    return int(head.split()[1]), canonical.read(body)


@pytest.fixture
def listening(world):
    from threading import Thread

    w = world()
    server = api.server(w.service, "127.0.0.1", 0)
    Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield w, server.server_port
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("change, status", [
    ({}, 200), ({"Content-Type": None}, 200), ({"Authorization": None}, 403), ({"Authorization": "{token}"}, 403), ({"Content-Length": None}, 422),
], ids=["as it is", "no content type", "no token", "no Bearer", "no length"])
def test_a_request_travels_as_the_example_says(listening, change, status):
    """The example with the token and the call of a machine that exists."""
    w, port = listening
    machine = w.machines["m1"]
    shown = read("wire.json")["request"]
    assert shown["body"] == read("calls.json")[0]["bytes"] and shown["headers"]["Authorization"] == f"Bearer {examples.TOKEN}"
    report = machine.report | {"at": w.clock.now(), "copies": machine.copies}
    body = canonical.write({"marks": {"newest": machine.marks[-1], "known": machine.known}, "call": {"report": report, "attempts": []}}).decode()
    headers = {
        "Authorization": shown["headers"]["Authorization"].replace(examples.TOKEN, machine.token),
        "Content-Length": str(len(body.encode())), "Content-Type": shown["headers"]["Content-Type"],
    }
    assert list(headers) == list(shown["headers"])
    headers |= {name: value and value.replace("{token}", machine.token) for name, value in change.items()}
    got, said = spoken(port, shown | {"headers": headers, "body": body})
    assert got == status, said


def test_the_largest_input_fits_into_the_answer_that_the_guide_promises(world):
    """Nothing in an input grows on its way, so an answer is never much larger than a request may be."""
    w = world()
    text = "\u0001" * 600_000 + "\n\"" * 100_000
    made = w.request(text=text)
    assert 3.8 * 2**20 < len(canonical.write(made)) < api.MOST
    assert w.submit(made)[0] == 200
    w.work()
    job = made["envelope"]["job_id"]
    machine = w.holder(job)
    entry = machine.take(job)
    machine.redeem(entry)
    w.work()
    said = machine.redeem(entry)
    assert said["inputs"]["text"] == text and len(canonical.write(said)) < 5 * 2**20


def test_a_real_request_can_be_as_long_as_the_example_says():
    assert read("wire.json")["most_bytes"] == {"journal": 64 * 2**20, "every other operation": 4 * 2**20}
    assert api.most("host", "journal") == 64 * 2**20 and api.most("host", "next") == api.most("caller", "submit") == 4 * 2**20
