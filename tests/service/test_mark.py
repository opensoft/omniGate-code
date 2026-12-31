"""The three files outside the database, and how a restored database is noticed."""

import threading

import psycopg
import pytest

from omnigate.service.records.mark import Mark
from omnigate.service.settings import NotStarted

scenario = pytest.mark.scenario


def run(w):
    return w.rows("SELECT * FROM run")[0]


def test_the_files_survive_a_restart(tmp_path):
    mark = Mark(tmp_path / "s")
    assert mark.key() is None
    mark.make_key()
    mark.raise_to("run-1", 3)
    mark.move(7)
    key = mark.key().private_bytes_raw()
    again = Mark(tmp_path / "s")
    assert (again.run, again.recovery, again.change) == ("run-1", 3, 7)
    assert again.key().private_bytes_raw() == key
    assert (tmp_path / "s" / "signing.key").stat().st_mode & 0o777 == 0o600


def test_the_mark_only_moves_forward(tmp_path):
    mark = Mark(tmp_path / "s")
    threads = [threading.Thread(target=mark.move, args=(n,)) for n in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert Mark(tmp_path / "s").change == 39


@scenario("A plain restart")
def test_a_plain_restart_raises_nothing(world):
    w = world()
    job = w.job()
    machine = w.holder(job)
    entry = machine.take()
    w.restart()
    assert (run(w)["recovery"], run(w)["recovering"]) == (1, False)
    machine.go(entry)
    w.work(2)
    assert w.status(job)["state"] == "verified"


def test_a_database_that_is_newer_than_the_mark_is_a_plain_restart(world):
    """The service can stop after the commit and before it moved the mark."""
    w = world()
    w.service.store.committed = lambda run: None
    w.job()
    w.restart()
    assert (run(w)["recovery"], run(w)["recovering"]) == (1, False)
    assert w.service.mark.change == run(w)["change"], "the mark catches up before anything leaves"


@scenario("Two changes become final at nearly the same time")
def test_a_restore_between_two_changes_at_once(world):
    """Both threads wait at the same gate. The numbers follow the order in which the changes became final."""
    w = world()
    gate, copies = threading.Barrier(2), []
    real = w.service.store.committed

    def committed(run):
        if not copies:
            copies.append((run["change"], w.server.copy(w.database)))
        real(run)

    def change(name):
        gate.wait()
        with w.service.store.change() as tx:
            tx.event(name)

    w.service.store.committed = committed
    w.service.store.idle.clear()
    threads = [threading.Thread(target=change, args=(name,)) for name in ("one", "two")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    (number, saved), last = copies[0], w.service.mark.change
    assert last == number + 1
    w.restore(saved)
    assert run(w)["recovering"] and run(w)["recovery"] == 2


@scenario("The database is restored to an earlier time")
def test_one_lost_change_is_enough(world):
    w = world()
    w.job()
    saved = w.backup()
    with w.service.store.change() as tx:
        tx.event("the last change")
    w.restore(saved)
    assert run(w)["recovering"] and run(w)["recovery"] == 2


def test_a_missing_mark_freezes(world):
    w = world()
    w.service.close()
    (w.folder / "state" / "mark.json").unlink()
    w.start()
    assert run(w)["recovering"] and run(w)["recovery"] == 2


def test_a_missing_recovery_number_stops_the_start(world):
    w = world()
    w.service.close()
    (w.folder / "state" / "recovery.json").unlink()
    with pytest.raises(NotStarted, match="recovery number"):
        w.start()


@scenario("An older backup from before a recovery is restored")
def test_a_backup_from_before_a_recovery_with_a_higher_change_number(world):
    w = world()
    early = w.backup()
    for _ in range(20):
        w.health()
    late = w.backup()
    w.restore(early)
    assert run(w)["recovery"] == 2 and run(w)["change"] < 45
    w.restore(late)
    assert run(w)["recovery"] == 3 and run(w)["recovering"]


@scenario("The service stops while it raises the number")
def test_a_stop_between_the_file_and_the_database(world):
    w = world()
    w.service.mark.raise_to(w.issuer.run, 2)
    w.restart()
    assert run(w)["recovery"] == 3 and run(w)["recovering"]


@scenario("The mark was restored too")
def test_the_operator_reports_a_restore_that_nothing_shows(world):
    w = world()
    mark = w.folder / "state" / "mark.json"
    kept = mark.read_bytes()
    saved = w.backup()
    job = w.job()
    w.restore(saved, start=False)
    mark.write_bytes(kept)
    w.start()
    assert not run(w)["recovering"] and not w.rows("SELECT * FROM jobs") and job, "nothing shows it"
    status, said = w.operator("restored")
    assert status == 200 and said["recovery"] == 2
    assert run(w)["recovering"] and w.service.mark.recovery == 2
    w.health()
    w.restart()
    assert run(w)["recovering"] and run(w)["recovery"] == 2


def test_a_copy_put_in_place_during_the_work_freezes_at_the_next_change(world):
    w = world()
    saved = w.backup()
    w.health()
    w.server.restore(w.database, saved)
    machine = w.machines["m1"]
    status, said = machine.call("health", {"report": machine.report | {"at": w.clock.now(), "copies": []}, "attempts": []})
    assert status == 500 and said["class"] == "unknown effect"
    assert run(w)["recovering"] and run(w)["recovery"] == 2


def test_a_mark_moves_before_an_answer_leaves(world):
    w = world()
    w.submit()
    assert w.service.mark.change == run(w)["change"]


def test_nobody_acts_on_a_change_before_its_mark_has_moved(world):
    """One thread is still writing the mark. Another reads the change and must wait for it."""
    w = world()
    store, gone, seen = w.service.store, threading.Event(), []
    real = store.committed

    def slow(run):
        gone.set()
        threading.Event().wait(0.3)
        real(run)

    store.committed = slow
    writer = threading.Thread(target=w.submit)
    writer.start()
    assert gone.wait(10)
    with store.read() as rows:
        seen.append((rows.run["change"], w.service.mark.change))
    writer.join()
    store.committed = real
    assert seen[0][0] <= seen[0][1]


def test_a_missing_key_stops_the_start(world):
    w = world()
    w.service.close()
    (w.folder / "state" / "signing.key").unlink()
    with pytest.raises(NotStarted, match="signing key"):
        w.start()


@scenario("A test is given a key")
def test_a_key_that_lies_there_before_the_first_start_is_not_used(world):
    w = world(start=False)
    (w.folder / "state").mkdir()
    (w.folder / "state" / "signing.key").write_bytes(b"k" * 32)
    w.start()
    assert w.service.key.private_bytes_raw() != b"k" * 32


def test_a_database_of_another_run_put_in_place_is_left_alone(world):
    w, other = world(), world()
    copy = other.backup()
    w.job()
    w.server.restore(w.database, copy)
    for _ in range(2):
        assert w.submit()[0] in (500, 503)
        w.work()
    with psycopg.connect(w.server.dsn(w.database)) as conn:
        found = conn.execute("SELECT run, recovery, recovering, (SELECT count(*) FROM jobs) FROM run").fetchone()
    assert found == (other.issuer.run, 1, False, 0)
    assert (w.service.mark.run, w.service.mark.recovery) == (w.issuer.run, 1)
