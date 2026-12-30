"""Stop the service at every point of a job, start it again, and count one start at most."""

import pytest

from testkit.crash import Points, Stopped

scenario = pytest.mark.scenario
ROUNDS = 40


class Path:
    """One job from the outside. Everyone repeats a call that got no answer."""

    def __init__(self, w, stop=False):
        self.w, self.stop = w, stop
        self.made = w.request()
        w.approve(self.made)
        self.job = self.made["envelope"]["job_id"]
        self.entry = None
        self.silent = 0

    def step(self):
        """The next thing that the caller or the machine would do. True at the end."""
        w, job = self.w, self.job
        if not self.done("submitted"):
            assert w.submit(self.made)[0] == 200
            self.mark("submitted")
        w.work()
        open_ones = [a for a in w.attempts(job) if a["state"] != "closed"]
        if self.stop and self.entry and "choice accepted" in self.entry["steps"] and not self.done("stop"):
            w.stop(job)
            self.mark("stop")
        machine = w.machines[open_ones[0]["machine"]] if open_ones else None
        if machine and self.entry is None:
            self.entry = machine.take(job)
            self.silent += self.entry is None
            if self.entry is None and self.silent == 3:
                # The launch was stored and never left. It is not sent again: the permit expires.
                w.wait(601)
                w.health()
        elif machine and self.entry["state"] == "new" and not self.entry["closed"]:
            if machine.redeem(self.entry).get("do") == "stop":
                machine.close(self.entry)
        elif machine and self.entry["state"] == "released":
            machine.start(self.entry)
        elif machine and self.entry["closed"] and not self.done("ended"):
            machine.report_end(self.entry)
            self.mark("ended")
        elif machine and "start reported" not in self.entry["steps"] and self.entry["state"] == "running":
            machine.report_start(self.entry)
        elif machine and self.entry["state"] == "running":
            machine.work(self.entry)
        elif machine and self.entry["result"] and "result reported" not in self.entry["steps"]:
            machine.report_result(self.entry)
        elif machine and self.entry["result"] and not self.done("ended"):
            machine.report_end(self.entry)
            self.mark("ended")
        if self.entry and self.entry["result"] and not self.done("ended") and not machine:
            w.machines["m1"].report_end(self.entry)
            self.mark("ended")
        said = w.status(job)
        waiting = w.rows("SELECT 1 FROM messages WHERE confirmed IS NULL AND call <> 'use'")
        return bool(said["state"] in ("verified", "stopped") and not waiting and not w.places())

    def done(self, name):
        return name in self.__dict__.setdefault("marks", set())

    def mark(self, name):
        self.__dict__.setdefault("marks", set()).add(name)


def walk(w, stop_at=None, stop=False):
    path, points = Path(w, stop), Points(stop_at)
    for _ in range(ROUNDS):
        try:
            with points.watch(w.service):
                if path.step():
                    return path, points
        except Stopped:
            w.restart()
    raise AssertionError(f"the job did not end after a stop at point {stop_at}: {w.status(path.job)}")


def check(w, path):
    counts = w.observer.counts()
    assert counts["starts"] <= 1 and counts["permits_that_released_input"] <= 1 and counts["most_values_for_one_permit"] <= 1
    assert w.rows("SELECT recovery, recovering FROM run") == [{"recovery": 1, "recovering": False}]
    assert len(w.rows("SELECT * FROM jobs")) == 1
    assert all(n <= 1 for n in w.parts.factory.signed_in.values()) and not w.parts.factory.out
    sent = [(r["job"], r["attempt"]) for r in w.parts.launcher.requests]
    assert len(sent) == len(set(sent)), "one attempt was launched twice"
    assert not w.rows("SELECT job, number FROM events WHERE kind = 'place released' GROUP BY 1, 2 HAVING count(*) > 1")


PUSH = {"push": True}


def points_of(server, stop):
    from testkit.world import World

    with World(server, PUSH) as w:
        path, points = walk(w, stop=stop)
        check(w, path)
        return points.passed


@scenario("The service restarts during a job")
@pytest.mark.parametrize("part", range(8))
@pytest.mark.parametrize("stop", [False, True], ids=["normal job", "stopped job"])
def test_a_stop_at_every_point(server, stop, part):
    """Every point is tried once. The parts only share the work between processes."""
    from testkit.world import World

    names = points_of(server, stop)
    assert len(names) > 30
    for number in range(1 + part, len(names) + 1, 8):
        with World(server, PUSH) as w:
            path, _ = walk(w, number, stop)
            check(w, path)
            state = w.status(path.job)["state"]
            assert state in (("verified",) if not stop else ("stopped", "verified")), (number, names[number - 1], state)
