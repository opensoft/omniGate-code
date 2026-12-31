"""Another program can check everything that the service sends, without any code of omniGate."""

import json
import shutil
import subprocess

import pytest

from omnigate.service import canonical, formats, identity
from testkit import examples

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
    assert said["count"]["refused"] == sum(len(read(name)["changed"]) for name in SIGNED) >= 12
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
], ids=["another machine", "nothing changed", "another key", "another digest", "another input", "another command"])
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
