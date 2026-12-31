"""The database itself refuses what must not exist twice. No service code is asked here."""

from contextlib import contextmanager
from threading import Barrier, Thread

import psycopg
import pytest
from psycopg.errors import IntegrityError

from omnigate.service.records.mark import Mark
from omnigate.service.records.store import Restored, Store, schema

NOW = "2026-01-01T12:00:00Z"


class Fixed:
    def now(self):
        return NOW


@pytest.fixture
def store(server, database, tmp_path):
    mark = Mark(tmp_path / "state")
    mark.raise_to("run-1", 1)
    mark.move(0)
    made = Store(server.dsn(database), mark, Fixed())
    with made.connection() as conn:
        conn.execute(schema("standalone-test"))
        conn.execute("INSERT INTO run (run, recovery) VALUES ('run-1', 1)")
    yield made
    made.close()


def job(tx, name="job-1"):
    tx.add("jobs", job=name, accepted=tx.number, scope="team", digest="sha256:0")


def attempt(tx, number=1, name="job-1", **more):
    return tx.add("attempts", job=name, number=number, placed=tx.number, recovery=1, machine="m1", **more)


def permit(tx, name="p1", number=1):
    tx.add("permits", permit=name, job="job-1", number=number, body={}, signature="s", expires=NOW)


CHOICE = {"choice": {"worker": "w"}, "worker": "w", "copy": 1}


@contextmanager
def refused():
    with pytest.raises(IntegrityError):
        yield


def test_one_job_for_one_job_id(store):
    with store.change() as tx:
        job(tx)
    with refused(), store.change() as tx:
        job(tx)


def test_one_open_attempt_for_a_job(store):
    with store.change() as tx:
        job(tx)
        attempt(tx)
    with refused(), store.change() as tx:
        attempt(tx, 2)
    with store.change() as tx:
        tx.set("attempts", {"job": "job-1", "number": 1}, state="held", held="silent")
    with refused(), store.change() as tx:
        attempt(tx, 2)
    with store.change() as tx:
        tx.set("attempts", {"job": "job-1", "number": 1}, state="closed", held=None, closed="never started", closing=tx.number)
        attempt(tx, 2)


def test_attempt_numbers_only_go_up(store):
    closed = {"state": "closed", "closed": "never started", "closing": 1}
    with store.change() as tx:
        job(tx)
        attempt(tx, 5, **closed)
    for number in (4, 5):
        with refused(), store.change() as tx:
            attempt(tx, number, **closed)
    with store.change() as tx:
        attempt(tx, 6)
        tx.add("listed", job="job-1", number=9, under=6, machine="m2", lost="the attempt")
        tx.set("attempts", {"job": "job-1", "number": 6}, state="closed", closed="decided", closing=tx.number)
    with refused(), store.change() as tx:
        attempt(tx, 8)


def test_one_receipt_for_an_operation(store):
    with store.change() as tx:
        tx.add("receipts", scope="team", operation="op", digest="a", answer={})
    with refused(), store.change() as tx:
        tx.add("receipts", scope="team", operation="op", digest="b", answer={})
    with store.change() as tx:
        tx.add("receipts", scope="other", operation="op", digest="b", answer={})


def test_one_redemption_of_a_permit(store):
    with store.change() as tx:
        job(tx)
        attempt(tx)
        permit(tx)
        tx.add("redemptions", permit="p1", nonce="n1", at=NOW)
    with refused(), store.change() as tx:
        tx.add("redemptions", permit="p1", nonce="n2", at=NOW)
    with refused(), store.change() as tx:
        permit(tx, "p2")


def test_one_accepted_choice_for_a_permit(store):
    with store.change() as tx:
        job(tx)
        attempt(tx)
        permit(tx)
        tx.add("choices", permit="p1", nonce="n1", choice={}, accepted=True, counted=False, at=NOW)
    with refused(), store.change() as tx:
        tx.add("choices", permit="p1", nonce="n2", choice={}, accepted=True, counted=False, at=NOW)


def test_one_attempt_takes_a_worker_copy(store):
    with store.change() as tx:
        for name in ("job-1", "job-2"):
            job(tx, name)
            attempt(tx, name=name, **CHOICE)
        tx.add("taken", job="job-1", number=1, worker="w", copy=1)
    with refused(), store.change() as tx:
        tx.add("taken", job="job-2", number=1, worker="w", copy=1)
    with store.change() as tx:
        tx.set("taken", {"job": "job-1", "number": 1}, freed=tx.number)
        tx.add("taken", job="job-2", number=1, worker="w", copy=1)


def test_a_reservation_is_released_once(store):
    with store.change() as tx:
        tx.add("reservations", job="j", number=1, machine="m1", charge=[1, 1, 1, 1], status="reserved", revision=1, until=NOW)
        tx.set("reservations", {"job": "j", "number": 1}, released=tx.number, how="ended")
    with refused(), store.change() as tx:
        tx.set("reservations", {"job": "j", "number": 1}, released=tx.number, how="again")


def test_an_accepted_choice_and_a_closed_attempt_stay(store):
    with store.change() as tx:
        job(tx)
        attempt(tx, **CHOICE)
    with refused(), store.change() as tx:
        tx.set("attempts", {"job": "job-1", "number": 1}, choice={"worker": "x"}, worker="x")
    with store.change() as tx:
        tx.set("attempts", {"job": "job-1", "number": 1}, state="closed", closed="stopped", closing=tx.number)
    with refused(), store.change() as tx:
        tx.set("attempts", {"job": "job-1", "number": 1}, state="open", closed=None, closing=None)


def test_only_a_decision_closes_an_attempt_that_lists_lost_ones(store):
    with store.change() as tx:
        job(tx)
        attempt(tx, state="held", held="lost records", lists=True)
    for how in ("verified", "stopped", "never started"):
        with refused(), store.change() as tx:
            tx.set("attempts", {"job": "job-1", "number": 1}, state="closed", held=None, closed=how, closing=tx.number)
    with store.change() as tx:
        tx.set("attempts", {"job": "job-1", "number": 1}, state="closed", held=None, closed="decided", closing=tx.number)


def test_a_stop_and_the_end_of_a_job_stay(store):
    with store.change() as tx:
        job(tx)
        tx.set("jobs", {"job": "job-1"}, stop=NOW, ended="stopped")
    with refused(), store.change() as tx:
        tx.set("jobs", {"job": "job-1"}, ended="verified")
    with refused(), store.change() as tx:
        tx.set("jobs", {"job": "job-1"}, stop=None)


@pytest.mark.parametrize("statement", ["UPDATE events SET kind = 'x'", "DELETE FROM events", "TRUNCATE events"])
def test_events_are_never_changed(store, statement):
    with store.change() as tx:
        tx.event("something")
    with refused(), store.change() as tx:
        tx.conn.execute(statement)


def test_every_record_names_the_mode(store):
    with store.read() as rows:
        tables = {r["relname"] for r in rows.all("SELECT relname FROM pg_class WHERE relkind = 'r' AND relnamespace = 'public'::regnamespace")}
        named = {r["table_name"] for r in rows.all("SELECT table_name FROM information_schema.columns WHERE column_name = 'mode' AND table_schema = 'public'")}
    assert tables == named and "attempts" in tables
    with pytest.raises(psycopg.errors.CheckViolation), store.change() as tx:
        tx.conn.execute("UPDATE run SET mode = 'real work'")


def test_changes_are_numbered_in_the_order_in_which_they_become_final(store):
    """Many threads at once: the numbers have no gap and follow the order of the commits."""
    start, order = Barrier(8), []
    seen = store.committed

    def committed(run):
        order.append(run["change"])
        seen(run)

    store.committed = committed

    def add():
        start.wait()
        for _ in range(5):
            with store.change() as tx:
                tx.event("one of many")

    threads = [Thread(target=add) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert order == list(range(1, 41)) and store.mark.change == 40


def test_a_failed_change_leaves_nothing(store):
    with pytest.raises(RuntimeError), store.change() as tx:
        job(tx)
        raise RuntimeError
    with store.read() as rows:
        assert rows.one("SELECT count(*) AS n FROM jobs")["n"] == 0
        assert rows.run["change"] == 0
    assert store.mark.change == 0


def test_a_copy_put_in_place_while_the_service_runs_is_noticed(store):
    for _ in range(3):
        with store.change() as tx:
            tx.event("something")
    with store.connection() as conn:
        conn.execute("UPDATE run SET change = 1")
    with pytest.raises(Restored), store.change() as tx:
        tx.event("something")
