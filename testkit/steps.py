"""Lead a job to a named point. Tests start from there."""


def placed(w, **more):
    """The machine has the permit and has shown nothing yet."""
    job = w.job(**more)
    machine = w.holder(job)
    return job, machine, machine.take(job)


def signed_out(w, **more):
    """The choice is accepted and the factory has signed the worker copy out."""
    job, machine, entry = placed(w, **more)
    assert machine.redeem(entry)["do"] == "ask again"
    w.work()
    return job, machine, entry


def released(w, **more):
    """The machine has the input and has not started."""
    job, machine, entry = signed_out(w, **more)
    assert machine.redeem(entry)["do"] == "start"
    return job, machine, entry


def running(w, **more):
    """The work runs, and its start is reported."""
    job, machine, entry = released(w, **more)
    assert machine.start(entry)
    machine.report_start(entry)
    return job, machine, entry


def lost(w, **more):
    """A held attempt: its work was started, and the machine was not heard for a day."""
    job, machine, entry = running(w, **more)
    w.wait(days=1)
    assert w.attempts(job)[-1]["state"] == "held"
    return job, machine, entry
