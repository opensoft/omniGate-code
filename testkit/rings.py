"""Test one version of the ring rules and say exactly what was tested.

`python -m testkit.rings --result` checks every example with both readers, checks that
each deliberately broken version is noticed, and prints the result.
`python -m testkit.rings --record` prints the release record. It needs git and an
unchanged checkout. `testkit/README.md` describes both.
"""

import argparse
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

import omnigate
from omnigate import ring_rules
from omnigate.rings.loader import DATA

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = Path(omnigate.__file__).resolve().parent
REPOSITORY = "opensoft/omniGate-code"
RESULT = "omnigate.ring-rules-result.1"
RECORD = "omnigate.release-record.1"
GROUP = "ring-rules"
READERS = {"python": ring_rules.run, "javascript": ring_rules.independent}


@dataclass(frozen=True)
class Broken:
    what: str  # what this version does wrong
    file: str  # the file that differs from the release
    old: str
    new: str
    reader: str  # the reader that is broken
    case: str  # the example that must notice it


BROKEN = {
    "no-capacity": Broken(
        "starts a job although the agreed share is used up",
        "rings/availability.py",
        "if any(x + y > z for x, y, z in zip(busy, cost, bound)):",
        "if False:",
        "python",
        "C05/constrain",
    ),
    "any-data": Broken(
        "sends restricted data to a shared machine",
        "rings/read.mjs",
        '    stop("release_denied");\n',
        "    ;\n",
        "javascript",
        "R11/constrain",
    ),
}


def digest(folder):
    """The digest of the list that `sha256sum` prints for all files, sorted by name."""
    files = {
        path.relative_to(folder).as_posix(): path
        for path in folder.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
    lines = [f"{sha256(files[name].read_bytes()).hexdigest()}  {name}\n" for name in sorted(files)]
    return sha256("".join(lines).encode()).hexdigest()


def index():
    return json.loads((DATA / "cases/index.json").read_bytes())


def cases():
    """Every example with the digests of its input and of its expected decision."""
    return [
        {
            "id": f"{row['case']}/{row['variant']}",
            "input_sha256": row["input_sha256"],
            "expected_sha256": row["expected_sha256"],
        }
        for row in index()["cases"]
    ]


def check(family=None):
    """The outcome of the examples in both readers. `collect` compares the digests."""
    found = {}
    for sample, expected in ring_rules.collect(family):
        readers = {}
        for name, read in READERS.items():
            try:
                ring_rules.compare(expected, read(sample))
                readers[name] = "passed"
            except (ring_rules.Difference, ring_rules.Invalid) as exc:
                readers[name] = f"failed: {exc}"
        found[f"{sample['case']}/{sample['variant']}"] = readers
    return [
        case | {"status": "passed" if set(found[case["id"]].values()) == {"passed"} else "failed", "readers": found[case["id"]]}
        for case in cases()
        if case["id"] in found
    ]


def broken(name):
    """Build one broken version beside the release, and see whether its case fails."""
    fault = BROKEN[name]
    with tempfile.TemporaryDirectory(prefix="omnigate-broken-") as folder:
        copy = Path(folder) / "omnigate"
        shutil.copytree(PACKAGE, copy, ignore=shutil.ignore_patterns("__pycache__"))
        text = (copy / fault.file).read_text()
        if text.count(fault.old) != 1:
            raise SystemExit(f"The broken version {name} no longer fits this release")
        (copy / fault.file).write_text(text.replace(fault.old, fault.new))
        said = subprocess.run(
            [sys.executable, "-m", "testkit.rings", "--family", fault.case.split("/")[0]],
            env=os.environ | {"PYTHONPATH": os.pathsep.join([folder, str(ROOT)]), "PYTHONDONTWRITEBYTECODE": "1"},
            cwd=folder,
            capture_output=True,
            text=True,
        )
        rows = {row["id"]: row for row in json.loads(said.stdout)["checks"]} if said.stdout else {}
        case = rows.get(fault.case, {"readers": {}})
        others = [case["readers"].get(reader) for reader in READERS if reader != fault.reader]
        return {
            "name": name,
            "what": fault.what,
            "file": fault.file,
            "reader": fault.reader,
            "case": fault.case,
            "package_sha256": digest(copy),
            "noticed": case["readers"].get(fault.reader, "").startswith("failed: ") and set(others) == {"passed"},
        }


def output(*words):
    """What a program prints, or nothing if it is missing or fails."""
    try:
        done = subprocess.run(words, capture_output=True, text=True)
    except OSError:
        return None
    return done.stdout if done.returncode == 0 else None


def git(*words):
    return output("git", "-C", str(ROOT), *words)


def tested():
    """What a reader of the files needs to find the same code again."""
    return {
        "version": re.search(r'^version = "(.+)"$', (ROOT / "pyproject.toml").read_text(), re.M)[1],
        "interface_version": ring_rules.INTERFACE_VERSION,
        "offers_service": importlib.util.find_spec("omnigate.service") is not None,
        "package_sha256": digest(PACKAGE),
        "test_kit_sha256": digest(ROOT / "testkit"),
        "dependencies": {"requirements.txt": sha256((ROOT / "requirements.txt").read_bytes()).hexdigest()},
    }


def result():
    started, contract, why = datetime.now(UTC), None, None
    try:
        checks = check()  # also checks that the index and every example use the same contract version
        contract = index()["schema_version"]
    except ring_rules.Invalid as exc:
        checks, why = [], str(exc)
    faults = [broken(name) for name in BROKEN]
    passed = sum(row["status"] == "passed" for row in checks)
    good = passed == len(checks) > 0 and all(fault["noticed"] for fault in faults)
    commit, changed, node = git("rev-parse", "HEAD"), git("status", "--porcelain"), output("node", "--version")
    return {
        "format": RESULT,
        "status": "passed" if good else "failed",
        **({"why": why} if why else {}),
        "started": f"{started:%Y-%m-%dT%H:%M:%SZ}",
        "finished": f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}",
        "source": {"repository": REPOSITORY, "commit": commit and commit.strip(), "changed": None if changed is None else bool(changed)},
        "tested": tested(),
        "tests": {"group": GROUP, "contract_version": contract, "collected": len(checks), "passed": passed, "failed": len(checks) - passed},
        "checks": checks,
        "broken_versions": faults,
        "environment": {
            "python": platform.python_version(),
            "node": node and node.strip(),
            "system": platform.system(),
        },
    }


def record():
    """What the release is. It is written after the commit, because it names the commit."""
    commit, tree = git("rev-parse", "HEAD"), git("ls-tree", "-r", "-z", "HEAD")
    if not commit or git("status", "--porcelain"):
        raise SystemExit("The release record needs an unchanged git checkout")
    if digest(ROOT / "src/omnigate") != digest(PACKAGE):
        raise SystemExit("The installed package is not the one in this checkout")
    lines = sorted(line.encode() for line in tree.split("\0") if line)
    faults = [broken(name) for name in BROKEN]
    if not all(fault["noticed"] for fault in faults):
        raise SystemExit("A broken version was not noticed")
    return {
        "format": RECORD,
        "repository": REPOSITORY,
        "commit": commit.strip(),
        "tree_sha256": sha256(b"".join(line + b"\n" for line in lines)).hexdigest(),
        **tested(),
        "changes": "CHANGELOG.md",
        "test_kit": "python -m testkit.rings --result",
        "result_format": RESULT,
        "groups": [{"name": GROUP, "contract_version": index()["schema_version"], "cases": cases(), "broken_versions": faults}],
    }


def main():
    parser = argparse.ArgumentParser(prog="python -m testkit.rings", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--result", action="store_true", help="run all tests and print the result")
    what.add_argument("--record", action="store_true", help="print the release record")
    what.add_argument("--family", help="print the outcome of one family of examples, e.g. C05")
    given = parser.parse_args()
    if given.family:
        made = {"checks": check(given.family)}
    else:
        made = result() if given.result else record()
    print(json.dumps(made, indent=1))
    return 1 if made.get("status") == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
