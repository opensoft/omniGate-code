"""The made-up machine as a program of its own, against the test kit as another one."""

import json
import os
import re
import resource
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from testkit import ending

scenario = pytest.mark.scenario
ROOT = Path(__file__).parents[2]


class Kit:
    """`python -m testkit --serve`, as a tester would start it."""

    def __init__(self, folder, *more, address="127.0.0.1:0"):
        self.folder = folder
        self.program = subprocess.Popen(
            [sys.executable, "-m", "testkit", "--serve", address, "--folder", str(folder / "out"), "--result", str(folder / "result.json"), *more],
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
            program.terminate()     # not killed: a kit that still runs has to remove its keys
        program.communicate(timeout=30)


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


def below(program):
    """This process and everything that it started."""
    found, more = [], [program.pid]
    while more:
        pid = more.pop()
        found.append(pid)
        for task in Path(f"/proc/{pid}/task").glob("*/children"):
            more += [int(child) for child in task.read_text().split()]
    return found


def listening(pids):
    """The addresses on which these processes wait for a connection, as the system sees it."""
    own = set()
    for pid in pids:
        for file in Path(f"/proc/{pid}/fd").iterdir():
            try:
                own.add(str(file.readlink()))
            except OSError:
                pass        # closed meanwhile
    found = []
    for name in ("tcp", "tcp6", "udp", "udp6"):
        for line in Path(f"/proc/net/{name}").read_text().splitlines()[1:]:
            row = line.split()
            if (row[3] == "0A" or name.startswith("udp")) and f"socket:[{row[9]}]" in own:
                address, port = row[1].split(":")
                found.append((".".join(str(int(address[n:n + 2], 16)) for n in (6, 4, 2, 0)) if len(address) == 8 else address, int(port, 16)))
    return found


@pytest.mark.parametrize("address", ["127.0.0.1", "127.0.0.2", "localhost"])
def test_nothing_but_the_wire_has_an_address(tmp_path, address):
    kit = Kit(tmp_path, address=address + ":0")
    try:
        pids = below(kit.program) + [kit.said["postgresql"]]
        host, port = kit.said["listens"].removeprefix("http://").split(":")
        assert host == address and listening(pids) == [(address.replace("localhost", "127.0.0.1"), int(port))]
    finally:
        kit.end()


@pytest.mark.parametrize("how", ["TERM", "HUP", "INT", "QUIT", "USR1", "PWR"])
def test_a_kit_that_is_asked_to_end_leaves_nothing_behind(tmp_path, how):
    kit = Kit(tmp_path)
    folders, database = [Path(one) for one in kit.said["folders"]], kit.said["postgresql"]
    assert kit.order("job hello")["job"] and all(one.is_dir() for one in folders) and Path(f"/proc/{database}").exists()
    assert (folders[0] / "state/signing.key").exists() and (tmp_path / "out/machine.json").exists()
    kit.program.send_signal(getattr(signal, "SIG" + how))
    kit.program.communicate(timeout=30)
    assert kit.program.returncode == 128 + getattr(signal, "SIG" + how)
    assert not [one for one in folders if one.exists()] and not list((tmp_path / "out").iterdir())
    assert not Path(f"/proc/{database}").exists()


def test_every_signal_that_would_end_the_kit_is_answered():
    """All but the two that nothing can answer, and those of a crash."""
    code = "import os, signal, sys\nsignal.signal(int(sys.argv[1]), signal.SIG_DFL)\nos.kill(os.getpid(), int(sys.argv[1]))\nsignal.sigtimedwait([], 0.2)"
    known = [one for one in signal.valid_signals() if int(one) < signal.SIGRTMIN and one not in (signal.SIGSTOP, signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU)]
    tried = {one: subprocess.Popen([sys.executable, "-c", code, str(int(one))], preexec_fn=no_core, stderr=subprocess.DEVNULL) for one in known if one != signal.SIGKILL}
    ends = {one for one, program in tried.items() if program.wait(30) != 0}
    crash = {signal.SIGABRT, signal.SIGBUS, signal.SIGFPE, signal.SIGILL, signal.SIGSEGV, signal.SIGSYS, signal.SIGTRAP}
    ignored = {signal.SIGPIPE, signal.SIGXFSZ}      # Python does that by itself
    assert ends - crash - ignored == set(ending.ASKED)


def no_core():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def test_the_kit_leaves_no_copy_of_its_memory(tmp_path):
    kit = Kit(tmp_path)
    try:
        limits = Path(f"/proc/{kit.program.pid}/limits").read_text().splitlines()
        assert next(line.split()[4] for line in limits if line.startswith("Max core file size")) == "0"
    finally:
        kit.end()


# The kit with another folder for its keys, so that this test sees only its own ones.
ELSEWHERE = "import sys; from pathlib import Path; from testkit import world; world.MEMORY = Path({!r}); from testkit.__main__ import main; sys.exit(main())"


def said(file):
    try:
        return file.read_text(errors="replace")
    except OSError:     # it has ended
        return ""


def test_a_kit_that_is_asked_to_end_while_it_starts_leaves_nothing_behind(tmp_path):
    """At six moments of the start, which takes about a second."""
    with tempfile.TemporaryDirectory(prefix="t-") as shown:     # a short path, because a socket file cannot have a long one
        programs = [subprocess.Popen(
            [sys.executable, "-c", ELSEWHERE.format(shown), "--serve", "127.0.0.1:0", "--folder", str(tmp_path / f"out-{n}")],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=ROOT, env=os.environ | {"TMPDIR": shown},
        ) for n in range(6)]
        for program in programs:
            time.sleep(0.25)
            program.terminate()
        for program in programs:
            program.communicate(timeout=60)
        assert not list(Path(shown).iterdir())
        assert not [one for one in Path("/proc").glob("[0-9]*/cmdline") if shown in said(one)], "a PostgreSQL still runs"
    assert not [out for out in tmp_path.glob("out-*") if list(out.iterdir())]


def test_the_made_up_machine_ends_when_the_kit_has_ended(tmp_path):
    kit = Kit(tmp_path)
    setup = tmp_path / "machine.json"
    setup.write_bytes((tmp_path / "out/machine.json").read_bytes())
    kit.end()
    done = subprocess.run(
        [sys.executable, "-m", "testkit.alone", "--setup", str(setup), "--starts", str(tmp_path / "starts"), "--patience", "0.5"],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert done.returncode == 3 and "nobody has answered" in done.stderr


def test_a_wrong_set_up_file_is_named(tmp_path):
    file = tmp_path / "machine.json"
    file.write_text('{"version": "provisional.omnigate.machine.1"}')
    done = subprocess.run(
        [sys.executable, "-m", "testkit.alone", "--setup", str(file), "--starts", str(tmp_path / "starts")], cwd=ROOT, capture_output=True, text=True,
    )
    assert done.returncode == 2 and "commands: this is missing" in done.stderr
