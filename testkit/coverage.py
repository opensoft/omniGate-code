"""Which test shows which ratified scenario.

`scenarios.json` lists every requirement and scenario of the ratified change with its tests.
`python -m testkit.coverage SPEC` writes the list again from the specification.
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


def make(text):
    tests = marked()
    return {
        "change": "add-standalone-service", "repository": "opensoft/omniGate-spec", "digest": canonical.digest(text),
        "requirements": [
            {"name": r["name"], "scenarios": [{"name": s, "tests": tests.get(s, [])} for s in r["scenarios"]]}
            for r in read(text)
        ],
    }


if __name__ == "__main__":
    FILE.write_text(json.dumps(make(Path(sys.argv[1]).read_text()), indent=1, ensure_ascii=False) + "\n")
