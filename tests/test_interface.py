"""The public module works as other components use it, and nothing else is needed."""

import ast
import json
import re
import subprocess
import sys
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest

from omnigate import ring_rules

ROOT = Path(__file__).resolve().parents[1]
RINGS = ROOT / "src/omnigate/rings"
SERVICE = ROOT / "src/omnigate/service"


def test_published_names():
    assert ring_rules.INTERFACE_VERSION == 1
    assert sorted(ring_rules.__all__) == [
        "Difference",
        "INTERFACE_VERSION",
        "Invalid",
        "collect",
        "compare",
        "evaluate",
        "independent",
        "replay",
        "run",
    ]
    assert all(hasattr(ring_rules, name) for name in ring_rules.__all__)


def test_a_component_checks_one_example():
    sample, expected = next(
        pair for pair in ring_rules.collect("R12") if pair[0]["variant"] == "transfer"
    )
    report = ring_rules.run(sample)
    ring_rules.compare(expected, report)
    ring_rules.compare(expected, ring_rules.independent(sample))
    assert ring_rules.replay(json.dumps(sample)) == report
    changed = deepcopy(expected)
    changed["steps"][0]["decision"]["reason"] = "changed"
    with pytest.raises(ring_rules.Difference):
        ring_rules.compare(changed, report)
    with pytest.raises(ring_rules.Invalid):
        ring_rules.replay("{}")
    malformed = deepcopy(sample)
    malformed["events"][0]["request"]["payload"]["extra"] = 1
    for reader in (ring_rules.run, ring_rules.independent):
        with pytest.raises(ring_rules.Invalid):
            reader(malformed)


def test_all_examples():
    assert ring_rules.evaluate() == {
        "families": 40,
        "variants": 90,
        "steps": 144,
        "readers": 2,
        "differences": 0,
    }


def test_the_rules_are_an_unchanged_copy():
    rows = {
        row["destination"]: row
        for row in json.loads((ROOT / "provenance.json").read_bytes())["files"]
    }
    files = {
        path.relative_to(ROOT).as_posix(): path
        for path in RINGS.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
    assert files.keys() == {name for name in rows if name.startswith("src/")}
    for name, path in files.items():
        assert not rows[name]["adapted"]
        assert sha256(path.read_bytes()).hexdigest() == rows[name]["sha256"], name


def test_no_other_foundry_component_is_imported():
    shared = set(sys.stdlib_module_names) | {"jsonschema", "referencing"}
    for path in (ROOT / "src").rglob("*.py"):
        service = SERVICE in path.parents
        allowed = shared | ({"cryptography", "psycopg"} if service else set())
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                names = [node.module]
            else:
                continue
            assert {name.split(".")[0] for name in names} <= allowed, path
    imports = re.findall(r"""(?:from|import)\s*\(?\s*["']([^"']+)["']""", (RINGS / "read.mjs").read_text())
    assert imports and all(name.startswith("node:") for name in imports)


def test_the_service_uses_only_the_published_ring_rules():
    for path in SERVICE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.level:
                depth = len(path.relative_to(SERVICE).parts)
                outside = node.level > depth
                names = [node.module] if node.module else [a.name for a in node.names]
                assert not outside or names == ["ring_rules"], path


def test_the_ring_rules_do_not_need_the_service():
    code = (
        "import sys; from omnigate import ring_rules; "
        "bad = [m for m in sys.modules if m.startswith(('omnigate.service', 'psycopg', 'cryptography'))]; "
        "sys.exit(bool(bad))"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0
