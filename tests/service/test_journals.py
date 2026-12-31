"""The service notices a machine that was set back, and does nothing with its call."""

import json
import shutil

import pytest

from omnigate.service import canonical
from testkit.crash import Points, Stopped
from testkit.machine import OTHER, Lost
from testkit.steps import released, running

scenario = pytest.mark.scenario
NEW = canonical.digest("a line that nobody knows")


def everything(w):
    """What the service holds, in the database and beside it."""
    names = [r["table_name"] for r in w.rows("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")]
    held = {name: sorted(map(repr, w.rows(f"SELECT * FROM {name}"))) for name in sorted(names)}
    return held, {file.name: file.read_bytes() for file in sorted((w.folder / "state" / "journals").iterdir())}


def stored(w, machine):
    return json.loads((w.folder / "state" / "journals" / f"{machine.name}.json").read_bytes())["journal"]


@scenario("A machine calls for the first time")
def test_the_first_call_stores_the_first_journal_mark(world):
    w = world(start=False)
    w.start()
    machine = w.machines["m1"]
    assert list((w.folder / "state" / "journals").iterdir()) == []
    assert machine.health()["class"] == "accepted"
    assert stored(w, machine) == machine.marks[-1]
    assert w.rows("SELECT contact IS NOT NULL AS here, called FROM machines WHERE machine = 'm1'") == [{"here": True, "called": True}]


@scenario("A machine was set back")
@pytest.mark.parametrize("operation, call", [
    ("health", None), ("next", {}), ("started", None), ("ended", None), ("journal", {"entries": []}), ("permit", None),
])
def test_a_call_with_another_journal_mark_changes_nothing(world, operation, call):
    w = world()
    job, machine, entry = released(w)
    saved = machine.save()
    assert machine.start(entry)
    machine.report_start(entry)
    ours = stored(w, machine)
    machine.set_back(saved)
    call = {
        "health": {"report": machine.report | {"at": w.clock.now(), "copies": []}, "attempts": []},
        "started": {"job": job, "number": 1}, "permit": {"job": job, "number": 1},
        "ended": {"attempt": {"job": job, "number": 1}, "proof": machine.never()},
    }.get(operation, call)
    w.clock.pass_(30)
    before = everything(w)
    for newest in (machine.marks[-1], NEW):         # a second call, also with a new line, gets the same answer
        status, said = machine.tell(operation, call, newest, machine.known)
        assert (status, said["class"], said.get("journal")) == (409, OTHER, ours)
        assert set(said) == {"class", "reason", "journal", "time"}, "nothing about any attempt"
    assert everything(w) == before


def test_a_permit_shown_by_a_machine_that_was_set_back_is_not_used(world):
    w = world()
    _, machine, entry = released(w)
    saved = machine.save()
    machine.start(entry)
    machine.set_back(saved)
    entry = machine.journal[entry["job"], entry["number"]]
    before = everything(w)
    said = machine.redeem(entry)
    assert said["class"] == OTHER and "inputs" not in said and machine.gone
    assert everything(w) == before
    assert not machine.start(entry) and w.observer.starts[entry["job"]] == 1


@scenario("A machine reports that its journal is lost")
@pytest.mark.parametrize("marks", ["none", "its own", "wrong ones"])
def test_the_report_of_a_lost_journal_is_always_taken(world, marks):
    w = world()
    _, machine, entry = released(w)
    saved = machine.save()
    machine.start(entry)
    ours = stored(w, machine)
    machine.set_back(saved)
    if marks == "none":
        status, said = machine.send("journal", {"call": {"lost": True}})
    else:
        newest, known = (machine.marks[-1], machine.known) if marks == "its own" else (NEW, NEW)
        status, said = machine.tell("journal", {"lost": True}, newest, known)
    assert status == 200 and said["class"] == "accepted"
    assert w.rows("SELECT out FROM machines WHERE machine = %s", machine.name) == [{"out": True}]
    assert stored(w, machine) == ours
    status, said = machine.tell("health", {"report": machine.report | {"at": w.clock.now(), "copies": []}, "attempts": []},
                                machine.marks[-1], machine.known)
    assert (status, said["journal"]) == (409, ours)


@scenario("A machine reports that its journal is lost")
def test_a_journal_that_was_lost_before_the_first_call(world):
    w = world(start=False)
    w.start()
    machine = w.machines["m1"]
    assert machine.send("journal", {"call": {"lost": True}})[0] == 200
    assert stored(w, machine) == "lost"
    assert w.rows("SELECT out FROM machines WHERE machine = 'm1'") == [{"out": True}]
    w.restart()
    status, said = machine.tell("next", {}, machine.marks[-1], None)
    assert (status, said["journal"]) == (409, "lost")
    assert not machine.found("lost"), "no journal holds this word, so the machine counts as set back"


def test_only_the_exact_report_of_a_loss_may_come_without_journal_marks(world):
    w = world()
    machine = w.machines["m1"]
    ours = stored(w, machine)
    for operation, call in (("next", {}), ("journal", {"entries": []}), ("journal", {"lost": True, "entries": []}), ("journal", {})):
        status, said = machine.send(operation, {"call": call})
        assert (status, said["class"], said["field"]) == (422, "refused", "marks")
    assert stored(w, machine) == ours


@pytest.mark.parametrize("change", [
    {"marks": {"newest": None, "known": None}}, {"marks": {"newest": "lost", "known": None}}, {"marks": {"newest": NEW}},
    {"marks": {"newest": NEW, "known": "x"}}, {"marks": None}, {"more": 1}, {"call": []},
])
def test_journal_marks_in_another_form_are_refused(world, change):
    w = world()
    machine = w.machines["m1"]
    before = everything(w)
    good = {"marks": {"newest": machine.marks[-1], "known": machine.known}, "call": {}}
    assert machine.send("next", good)[0] == 200
    status, said = machine.send("next", good | change)
    assert status == 422 and said["class"] == "refused"
    assert everything(w)[1] == before[1]


@scenario("An answer was lost")
def test_a_lost_answer_is_told_apart_from_a_machine_that_was_set_back(world):
    w = world()
    _, machine, entry = released(w)
    old = machine.known
    machine.lose = ["health"]
    machine.write("something")
    with pytest.raises(Lost):
        machine.health()
    assert machine.known == old and stored(w, machine) == machine.marks[-1]
    seen = len(machine.refused)
    w.clock.pass_(20)
    assert machine.health()["class"] == "accepted" and len(machine.refused) == seen
    assert w.rows("SELECT contact FROM machines WHERE machine = %s", machine.name) == [{"contact": w.clock.now()}]
    assert machine.start(entry)


@scenario("The service stops halfway")
def test_a_stop_after_the_journal_mark_and_before_the_call(world):
    w = world()
    job, machine, entry = running(w)
    machine.work(entry)
    before = stored(w, machine)
    machine.write("something")
    with pytest.raises(Stopped), Points("before the change is final").watch(w.service):
        machine.report_result(entry)
    assert stored(w, machine) == machine.marks[-1] != before
    assert not w.rows("SELECT * FROM results")
    w.restart()
    assert machine.tell("result", entry["result"], machine.marks[-1], before)[1]["journal"] == machine.marks[-1]
    assert not w.rows("SELECT * FROM results")
    assert machine.report_result(entry)["result"] == "waiting"
    machine.report_end(entry)
    w.work()
    assert w.status(job)["state"] == "verified"


@scenario("Only the journal marks were set back")
def test_only_the_journal_marks_and_the_disk_go_back(world):
    w = world()
    job, machine, entry = released(w)
    disk = machine.save()
    folder, copy = w.folder / "state" / "journals", w.folder / "saved"
    shutil.copytree(folder, copy)
    assert machine.start(entry)
    w.service.close()
    shutil.rmtree(folder)
    shutil.copytree(copy, folder)
    w.start()
    machine.set_back(disk)
    entry = machine.journal[job, 1]
    assert not machine.start(entry) and not machine.gone
    said = machine.redeem(entry)
    assert (said["do"], said["start_allowed"]) == ("stop", True)
    machine.report_end(entry)
    w.work()
    assert w.observer.starts[job] == 1 and w.attempts(job)[-1]["state"] == "held"


def test_the_disk_goes_back_and_the_machine_denies_everything(world):
    """Even a machine that claims that it received nothing gets no second start."""
    w = world()
    job, machine, entry = released(w)
    folder, copy = w.folder / "state" / "journals", w.folder / "saved"
    shutil.copytree(folder, copy)
    assert machine.start(entry)
    w.service.close()
    shutil.rmtree(folder)
    shutil.copytree(copy, folder)
    w.start()
    machine.call("ended", {"attempt": {"job": job, "number": 1}, "proof": machine.never()})
    w.work(3)
    assert w.attempts(job)[-1]["state"] == "held" and len(w.attempts(job)) == 1


@scenario("Only the database was restored")
def test_a_restored_database_keeps_the_newest_journal_mark(world):
    w = world()
    saved = w.backup()
    _, machine, _ = running(w)
    ours = stored(w, machine)
    w.restore(saved)
    assert stored(w, machine) == ours
    said = machine.health()
    assert said["class"] == "accepted" and said["send"] == "journal"
    assert machine.send_journal()["class"] == "accepted"


@scenario("The service forgot a machine")
def test_a_service_that_forgot_a_machine_takes_its_journal_mark_again(world):
    w = world(start=False)
    w.start()
    machine = w.machines["m1"]
    saved, copy = w.backup(), w.folder / "saved"
    w.service.close()
    shutil.copytree(w.folder / "state", copy)
    w.start()
    machine.health()
    known = machine.known
    w.service.close()
    w.server.restore(w.database, saved)
    shutil.rmtree(w.folder / "state")
    shutil.copytree(copy, w.folder / "state")
    w.start()
    status, said = machine.tell("next", {}, machine.marks[-1], known)
    assert (status, said["journal"]) == (409, None)
    assert machine.health()["class"] == "accepted" and stored(w, machine) == machine.marks[-1]


def test_a_journal_mark_is_on_the_disk_before_the_call_is_carried_out(world, monkeypatch):
    from omnigate.service.api import WAYS

    w = world()
    machine = w.machines["m1"]
    seen, real = [], WAYS["host"]["next"]
    monkeypatch.setitem(WAYS["host"], "next", lambda *args: (seen.append(stored(w, machine)), real(*args))[1])
    machine.write("something")
    machine.next()
    assert seen == [machine.marks[-1]]


def test_the_journal_marks_are_not_in_the_database(world):
    w = world()
    _, machine, entry = running(w)
    machine.work(entry)
    machine.report_result(entry)
    held = repr(everything(w)[0])
    assert not [mark for mark in machine.marks if mark in held]


def test_journal_marks_of_two_machines_stay_apart(world):
    w = world()
    first, second = w.machines["m1"], w.machines["m2"]
    assert stored(w, first) != stored(w, second)
    status, said = second.tell("next", {}, second.marks[-1], first.known)
    assert (status, said["journal"]) == (409, stored(w, second))


def test_a_stranger_leaves_no_journal_mark(world):
    w = world()
    before = everything(w)
    stranger = w.issuer.identity("host", "m9")
    body = canonical.write({"marks": {"newest": NEW, "known": None}, "call": {}})
    from omnigate.service.api import answer

    assert answer(w.service, "host", "next", stranger.token, body)[0] == 403
    assert answer(w.service, "host", "next", "x.y", body)[0] == 403
    assert everything(w) == before
