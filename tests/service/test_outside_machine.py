"""The made-up machine as a program of its own, against the test kit as another one."""

import json
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

scenario = pytest.mark.scenario
ROOT = Path(__file__).parents[2]


class Kit:
    """`python -m testkit --serve`, as a tester would start it."""

    def __init__(self, folder, *more):
        self.folder = folder
        self.program = subprocess.Popen(
            [sys.executable, "-m", "testkit", "--serve", "127.0.0.1:0", "--folder", str(folder / "out"), "--result", str(folder / "result.json"), *more],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=ROOT,
        )
        self.said = json.loads(self.program.stdout.readline() or self.fail())

    def fail(self):
        raise AssertionError(self.program.communicate(timeout=10)[1])

    def order(self, line):
        self.program.stdin.write(line + "\n")
        self.program.stdin.flush()
        return json.loads(self.program.stdout.readline() or self.fail())

    def until(self, line, right, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            said = self.order(line)
            if right(said):
                return said
            time.sleep(0.05)
        raise AssertionError(said)

    def end(self):
        said = self.order("end")
        self.program.communicate(timeout=30)
        assert self.program.returncode == 0
        return said


@pytest.fixture
def play(tmp_path):
    started = []

    def make(*more, jobs=1):
        kit = Kit(tmp_path, *more)
        machine = subprocess.Popen(
            [sys.executable, "-m", "testkit.alone", "--setup", kit.said["set-up file"], "--starts", str(tmp_path / "starts"), "--jobs", str(jobs), "--every", "0.3"],
            cwd=ROOT, stderr=subprocess.PIPE, text=True,
        )
        started.extend([kit.program, machine])
        return kit, machine

    yield make
    for program in started:
        if program.poll() is None:
            program.kill()
        program.communicate(timeout=10)


def starts(tmp_path):
    file = tmp_path / "starts"
    return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []


@scenario("A combination test comes before the source rules are ratified")
def test_one_job_between_two_programs(play, tmp_path):
    kit, machine = play()
    job = kit.order("job Grüße 👩‍🚀")["job"]
    kit.until("status", lambda said: said["state"] == "verified")
    assert machine.wait(20) == 0, machine.stderr.read()
    kit.end()
    assert [row["job"] for row in starts(tmp_path)] == [job]
    result = json.loads((tmp_path / "result.json").read_text())
    counts = result["counts"]
    assert (counts["answers_with_input"], counts["permits_that_released_input"]) == (1, 1)
    assert result["mode"] == "combination-test" and result["jobs"][job]["outcome"]["verified"]
    assert all(re.fullmatch("[0-9a-f]{40}", row["revision"]) for row in result["source_rules"]) and len(result["source_rules"]) == 2
    assert not list((tmp_path / "out").iterdir())


# A lost launch is not here. It is never handed out again, so its attempt ends with the permit.
STEPS = ["health", "permit", "redeem", "input", "about to start", "started", "result", "ended"]


def test_every_answer_is_lost_once(play, tmp_path):
    """One lost answer after the other, in one job."""
    kit, machine = play()
    for step in STEPS:
        assert "error" not in kit.order(f"at after {step} lose")
    job = kit.order("job hello")["job"]
    kit.until("status", lambda said: said["state"] == "verified", 40)
    assert machine.wait(20) == 0, machine.stderr.read()
    counts = kit.end()["counts"]
    assert counts["waiting"] == [] and counts["permits_that_released_input"] == 1
    assert [row["job"] for row in starts(tmp_path)] == [job]


def test_a_wrong_set_up_file_is_named(tmp_path):
    file = tmp_path / "machine.json"
    file.write_text('{"version": "provisional.omnigate.machine.1"}')
    done = subprocess.run(
        [sys.executable, "-m", "testkit.alone", "--setup", str(file), "--starts", str(tmp_path / "starts")], cwd=ROOT, capture_output=True, text=True,
    )
    assert done.returncode == 2 and "commands: this is missing" in done.stderr
