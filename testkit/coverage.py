"""Which test shows which ratified scenario.

`scenarios.json` lists every requirement and scenario of the service with its tests.
`python -m testkit.coverage SPEC CHANGE` writes the list again: from the specification, and from
the ratified change that is not part of it yet.
"""

import ast
import json
import re
import sys
from pathlib import Path

from omnigate.service import canonical

HERE = Path(__file__).parent
FILE = HERE / "scenarios.json"
TESTS = HERE.parent / "tests" / "service"


def listed():
    return json.loads(FILE.read_text())


def names(found):
    return [s["name"] for r in found["requirements"] for s in r["scenarios"]]


def marked(folder=TESTS):
    """By scenario: the tests in the source that name it."""
    found = {}
    for file in sorted(folder.glob("test_*.py")):
        for node in ast.parse(file.read_text()).body:
            if not isinstance(node, ast.FunctionDef):
                continue
            for mark in node.decorator_list:
                if isinstance(mark, ast.Call) and isinstance(mark.func, ast.Name) and mark.func.id == "scenario":
                    for word in mark.args:
                        found.setdefault(ast.literal_eval(word), []).append(f"{file.name}::{node.name}")
    return found


def read(text):
    """The requirements and scenarios of a specification, in its own order."""
    found = []
    for kind, name in re.findall(r"^(### Requirement|#### Scenario): (.+)$", text, re.MULTILINE):
        if kind == "### Requirement":
            found.append({"name": name, "scenarios": []})
        else:
            found[-1]["scenarios"].append(name)
    return found


def changed(found, text):
    """The requirements after a ratified change: renamed, then replaced, then the new ones."""
    kinds = dict(re.findall(r"^## (RENAMED|MODIFIED|ADDED) Requirements\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL))
    if set(re.findall(r"^## (\w+) Requirements", text, re.MULTILINE)) - set(kinds) or not kinds:
        raise ValueError("this change does something that is not read here")
    names = dict(re.findall(r"FROM: `### Requirement: (.+)`\n- TO: `### Requirement: (.+)`", kinds.get("RENAMED", "")))
    found = [r | {"name": names.get(r["name"], r["name"])} for r in found]
    new = {r["name"]: r for r in read(kinds.get("MODIFIED", ""))}
    if (set(new) | set(names.values())) - {r["name"] for r in found}:
        raise ValueError("this change names a requirement that the specification does not have")
    return [new.get(r["name"], r) for r in found] + read(kinds.get("ADDED", ""))


def make(text, change=None):
    tests = marked()
    found = read(text) if change is None else changed(read(text), change)
    return {
        "change": "add-omnimanager", "repository": "opensoft/omniGate-spec",
        "digests": {"specification": canonical.digest(text), "change": change and canonical.digest(change)},
        "requirements": [
            {"name": r["name"], "scenarios": [{"name": s, "tests": tests.get(s, [])} for s in r["scenarios"]]} for r in found
        ],
    }


if __name__ == "__main__":
    FILE.write_text(json.dumps(make(*(Path(name).read_text() for name in sys.argv[1:])), indent=1, ensure_ascii=False) + "\n")
