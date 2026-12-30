"""One job from the outside, where everyone repeats a call that got no answer."""

from .crash import Points, Stopped
from .machine import Lost

ROUNDS = 60


class Walk:
    def __init__(self, w, stop=False):
        self.w, self.stop = w, stop
        self.made = w.request()
        w.approve(self.made)
        self.job = self.made["envelope"]["job_id"]
        self.entry, self.silent, self.done = None, 0, set()

    def step(self):
        """The next thing that the caller and the machine would do. True at the end."""
        w, job = self.w, self.job
        if "submitted" not in self.done:
            if w.submit(self.made)[0] != 200:
                return False
            self.done.add("submitted")
        w.work()
        if self.stop and self.entry and "choice accepted" in self.entry["steps"] and "stop" not in self.done:
            w.stop(job)
            self.done.add("stop")
        if self.entry is None:
            self.begin()
        else:
            self.go_on(self.machine, self.entry)
        waiting = w.rows("SELECT 1 FROM messages WHERE confirmed IS NULL AND call <> 'use'")
        return w.status(job)["state"] in ("verified", "stopped") and not waiting and not w.places()

    def begin(self):
        w = self.w
        attempt = next((a for a in w.attempts(self.job) if a["state"] != "closed"), None)
        if attempt is None:
            w.health()
            return
        self.machine = w.machines[attempt["machine"]]
        self.entry = self.machine.take(self.job)
        if self.entry is None:
            self.silent += 1
            if self.silent % 3 == 0:
                # The launch was stored and never came. It is not sent again: the permit expires.
                w.wait(601)
                w.health()

    def go_on(self, machine, entry):
        """What this machine does next. A machine repeats what was not answered."""
        steps = entry["steps"]
        if entry["closed"] or entry["result"] and "result reported" in steps:
            machine.report_end(entry, entry.get("proof"))
            if entry["result"] is None:
                self.entry = None       # nothing started here, so the job may come again
        elif entry["state"] == "new":
            if machine.redeem(entry).get("do") == "stop":
                machine.close(entry)
        elif entry["state"] == "released":
            machine.start(entry)
        elif entry["state"] == "running" and "start reported" not in steps:
            machine.report_start(entry)
        elif entry["state"] == "running":
            machine.work(entry)
        else:
            machine.report_result(entry)


def walk(w, stop_at=None, stop=False):
    """Take one job to its end, with one stop of the service on the way."""
    path, points = Walk(w, stop), Points(stop_at)
    for _ in range(ROUNDS):
        try:
            with points.watch(w.service):
                if path.step():
                    return path, points
        except Stopped:
            w.restart()
        except Lost:
            pass
    raise AssertionError(f"the job did not end ({stop_at}): {w.status(path.job)}")


def check(w, repeated=False):
    """What has to be true at the end of every walk, whatever went wrong on the way.

    `repeated` says that the network itself delivered a launch request twice.
    """
    counts = w.observer.counts()
    assert counts["starts"] <= 1 and counts["permits_that_released_input"] <= 1 and counts["most_values_for_one_permit"] <= 1
    assert w.rows("SELECT recovery, recovering FROM run") == [{"recovery": 1, "recovering": False}]
    assert len(w.rows("SELECT * FROM jobs")) == 1
    assert all(n <= 1 for n in w.parts.factory.signed_in.values()) and not w.parts.factory.out
    assert not w.rows("SELECT job, number FROM events WHERE kind = 'place released' GROUP BY 1, 2 HAVING count(*) > 1")
    sent = [(r["job"], r["attempt"]) for r in w.parts.launcher.requests]
    assert repeated or len(sent) == len(set(sent)), "one attempt was launched twice"
