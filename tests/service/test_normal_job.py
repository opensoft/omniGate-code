"""One normal job through a real program, over HTTP, from the request to the recorded result."""

import subprocess
import sys

import pytest

from testkit.__main__ import once
from testkit.outside import NoStart, Outside

scenario = pytest.mark.scenario


@scenario("A developer tests the service alone")
def test_one_job_through_the_real_program(server):
    seen = once(server)
    assert seen["passed"], seen
    assert (seen["counts"]["starts"], seen["counts"]["answers_with_input"], seen["accepted_choices"]) == (1, 1, 1)


def test_the_program_is_killed_and_started_again_during_a_job(server):
    with Outside(server) as w:
        made = w.request()
        w.submit(made)
        job = made["envelope"]["job_id"]
        w.restart()
        w.until(lambda: w.attempts(job))
        machine = w.holder(job)
        entry = w.until(lambda: machine.take(job))
        machine.redeem(entry)
        w.restart()
        w.until(lambda: machine.redeem(entry)["do"] == "start")
        machine.start(entry)
        w.restart()
        machine.report_start(entry)
        machine.work(entry)
        machine.report_result(entry)
        w.restart()
        machine.report_end(entry)
        w.until(lambda: w.status(job)["outcome"]["recorded"])
        assert w.observer.starts[job] == 1 and w.observer.counts()["permits_that_released_input"] == 1
        assert w.rows("SELECT recovery, recovering FROM run") == [{"recovery": 1, "recovering": False}]


@pytest.mark.parametrize("changes, setting", [({"mode": "real-work"}, "mode"), ({"signing_key": "00"}, "signing_key")])
def test_the_program_says_why_it_does_not_start(server, changes, setting):
    w = Outside(server, start=False)
    try:
        with pytest.raises(NoStart, match=f"did not start: {setting}: "):
            w.start(**changes)
        assert w.program.returncode == 2
    finally:
        w.service = None
        w.close()


def test_the_program_needs_a_settings_file():
    done = subprocess.run(
        [sys.executable, "-m", "omnigate.service", "serve", "--settings", "/nowhere.json"], capture_output=True, text=True
    )
    assert done.returncode == 2 and "cannot be read" in done.stderr
