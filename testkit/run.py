"""Run all tests in several processes at once and write one result file.

A test without a result counts as failed, for example because its process was interrupted.
The result says which ratified scenarios were shown, and carries the counts of the observer.
"""

import json
import os
import platform
import secrets
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from omnigate.service import canonical

from . import coverage
from .database import programs
from .plugin import total

ROOT = Path(__file__).parent.parent
FORMAT = "provisional.omnigate.test-result.1"


def now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def digest(*folders, only=(".py", ".json", ".sql", ".mjs")):
    """One digest over every file below these folders, with the name of each."""
    files = sorted(p for folder in folders for p in (ROOT / folder).rglob("*") if p.suffix in only and p.is_file())
    return canonical.digest({str(p.relative_to(ROOT)): canonical.digest(p.read_text()) for p in files})


def commit():
    """The commit that was tested, and whether files differ from it. Nothing outside git needs this."""
    def git(*words):
        done = subprocess.run(["git", "-C", str(ROOT), *words], capture_output=True, text=True)
        return done.stdout.strip() if done.returncode == 0 else None

    return {"commit": git("rev-parse", "HEAD"), "changed": bool(git("status", "--porcelain"))}


def pytest(root, *words):
    env = os.environ | {"PYTHONPATH": os.pathsep.join([str(ROOT), *filter(None, [os.environ.get("PYTHONPATH")])])}
    return subprocess.Popen(
        [sys.executable, "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider", *words],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=root, env=env,
    )


def run(paths, parts=None, required=None, say=print, root=ROOT):
    """Collect, run in parts, and judge. `required` names the scenarios that have to be shown."""
    parts = parts or min(16, (os.cpu_count() or 2) + 2)
    started = now()
    with tempfile.TemporaryDirectory(prefix="omnigate-result-") as folder:
        listed = Path(folder) / "tests.json"
        collecting = pytest(root, "--collect-only", f"--list-file={listed}", *paths)
        said = collecting.communicate()[0]
        if collecting.returncode or not listed.exists():
            say(said)
            return {"format": FORMAT, "status": "failed", "started": started, "finished": now(), "why": "the tests cannot be collected"}
        names = json.loads(listed.read_text())
        groups = [names[n::parts] for n in range(parts) if names[n::parts]]
        files = [Path(folder) / f"part-{n}.json" for n in range(len(groups))]
        running = [pytest(root, f"--result-part={file}", *group) for file, group in zip(files, groups)]
        for one in running:
            said = one.communicate()[0]
            if one.returncode:
                say(said)
        found = [json.loads(file.read_text()) for file in files if file.exists()]
    given = {row["id"]: row for part in found for row in part["tests"]}
    checks = [given.get(name) or {"id": name, "status": "no result", "why": "its process ended early", "scenarios": []} for name in names]
    shown = {name for row in checks if row["status"] == "passed" for name in row["scenarios"]}
    missing = sorted(set(required or ()) - shown)
    left = [path for part in found for path in part["left"]]
    programs = sum(part["programs"] for part in found)
    skipped = [name for part in found for name in part["skipped"]]
    count = {status: sum(row["status"] == status for row in checks) for status in ("passed", "failed", "no result")}
    good = count["passed"] == len(names) > 0 and not missing and not left and not skipped
    good = good and not programs and all(one.returncode == 0 for one in running)
    return {
        "format": FORMAT, "status": "passed" if good else "failed", "started": started, "finished": now(),
        "tests": {"collected": len(names)} | count, "counts": total(part["counts"] for part in found),
        "scenarios": {"required": len(set(required or ())), "missing": missing},
        "cleanup": {
            "result": "removed" if not left and not programs and len(found) == len(groups) else "unverified",
            "programs": programs, "left": left,
        },
        "checks": checks,
    }


def everything(parts=None, say=print):
    """The whole suite, with everything that a later receipt needs to know about the run."""
    listed = coverage.listed()
    result = run([str(ROOT / "tests")], parts, required=coverage.names(listed), say=say)
    return result | {
        "run": f"omnigate-{result['started'].replace(':', '')}-{secrets.token_hex(4)}",
        "requirements": judged(listed, result.get("checks", [])),
        "dependencies": {name: canonical.digest((ROOT / name).read_text()) for name in ("requirements.txt", "requirements-service.lock")},
        "source": {"repository": "opensoft/omniGate-code"} | commit(),
        "mode": "standalone-test",
        "digests": {
            "service": digest("src"), "steps": digest("tests", "testkit"), "settings": digest("testkit/settings"),
            "scenarios": canonical.digest(listed),
        },
        "environment": {"python": platform.python_version(), "postgresql": postgres(), "system": platform.system()},
    }


def judged(listed, checks):
    """Each requirement with its state: every scenario shown, and no test of it failed."""
    by = {}
    for row in checks:
        for name in row["scenarios"]:
            by.setdefault(name, []).append(row["status"])
    return [
        {
            "name": r["name"], "scenarios": len(r["scenarios"]),
            "status": "passed" if all(set(by.get(s["name"], ["no result"])) == {"passed"} for s in r["scenarios"]) else "failed",
        }
        for r in listed["requirements"]
    ]


def postgres():
    said = subprocess.run([programs() / "postgres", "--version"], capture_output=True, text=True).stdout
    return said.split()[2] if said else None
