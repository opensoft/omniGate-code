"""The tests can fail: each broken version is noticed by the test that it names."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from testkit.broken import ALL
from testkit.outside import NoStart, Outside

scenario = pytest.mark.scenario
ROOT = Path(__file__).parents[2]
# These are about the kit itself and not about a rule of the service.
KIT = {
    "test_broken.py", "test_database.py", "test_outside_machine.py", "test_result_file.py", "test_scenarios.py", "test_testkit.py",
}


class Program(Outside):
    """A broken version that runs as a program."""

    def __init__(self, server, name):
        self.command = ["-m", "testkit.broken", name]
        super().__init__(server, start=False)


def test_there_is_one_for_each_group_of_tests():
    groups = {file.name for file in Path(__file__).parent.glob("test_*.py")} - KIT
    assert groups == {Path(one.test.split("::")[0]).name for one in ALL.values()}


@scenario("A broken version is tested")
@pytest.mark.parametrize("name", ALL)
def test_the_named_test_notices(name, tmp_path):
    part = tmp_path / "part.json"
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--broken={name}", f"--result-part={part}", ALL[name].test],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert part.exists(), done.stdout[-3000:] + done.stderr[-3000:]
    (row,) = json.loads(part.read_text())["tests"]
    assert done.returncode == 1 and row["status"] == "failed", done.stdout[-3000:]
    # The test has to fail because of what it expects, and not because something else broke.
    assert row["why"] in ("call: AssertionError", "call: Failed"), row["why"] + "\n" + done.stdout[-3000:]


@scenario("A broken version is started for real work")
@pytest.mark.parametrize("name", ["used-permit", "wide-limits"])
def test_a_broken_version_refuses_real_work(server, name):
    w = Program(server, name)
    try:
        for mode in ("real-work", None, "test"):
            with pytest.raises(NoStart, match="did not start: mode"):
                w.start(mode=mode)
            assert w.program.returncode == 2
        w.start()
        assert w.ask("caller", "capabilities")[0] == 200
    finally:
        if w.program.poll() is not None:
            w.service = None
        w.close()
