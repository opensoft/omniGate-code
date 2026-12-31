"""The service starts for a test only, or it says which setting is wrong."""

import json
import shutil
import subprocess
import sys

import psycopg
import pytest

from omnigate.service import moments
from omnigate.service.settings import NotStarted, load

scenario = pytest.mark.scenario


def refused(w, match, **changes):
    with pytest.raises(NotStarted, match=match) as fault:
        w.start(**changes)
    return fault.value.setting


@scenario("The settings ask for real work")
@pytest.mark.parametrize("mode", ["real-work", "", None, ["standalone-test"]])
def test_every_other_mode_is_refused(world, mode):
    w = world(start=False)
    assert refused(w, "starts only as 'standalone-test' or 'combination-test'", mode=mode) == "mode"


def test_the_mode_stands_in_every_permit_and_record(world):
    names_its_mode(world(), "standalone-test")


@scenario("A combination test starts")
def test_a_combination_test_starts_and_runs_a_job(combination):
    names_its_mode(combination(), "combination-test")


def names_its_mode(w, mode):
    """One whole job. Every permit, record and signed copy of it names the mode."""
    job = w.job()
    machine = w.holder(job)
    entry = machine.go()
    w.work()
    assert w.status(job)["state"] == "verified" and w.observer.starts[job] == 1
    assert {row["mode"] for row in w.rows("SELECT body->>'mode' AS mode FROM permits")} == {mode}
    assert entry["input"]["worker_record"]["body"]["mode"] == mode
    assert w.ask("caller", "capabilities")[1]["mode"] == mode
    with w.service.store.read() as rows:
        tables = [r["table_name"] for r in rows.all(
            "SELECT table_name FROM information_schema.columns WHERE table_schema = 'public' AND column_name = 'mode'")]
        found = {t: {r["mode"] for r in rows.all(f"SELECT DISTINCT mode FROM {t}")} for t in tables}
    assert len(found) > 10 and set().union(*found.values()) == {mode}, found


def test_a_combination_test_takes_no_other_clock(combination):
    w = combination(start=False)
    clock = {"url": w.parts.url("clock"), "name": w.parts.clock.name}
    assert refused(w, "real clock", parts=w.settings["parts"] | {"clock": clock}) == "parts.clock"


@pytest.mark.parametrize("first, then", [("world", "combination-test"), ("combination", "standalone-test")])
def test_the_records_of_one_mode_are_not_used_in_the_other(request, first, then):
    w = request.getfixturevalue(first)()
    w.service.close()
    w.clock = moments.System()      # a combination test takes no other one
    assert refused(w, "were made in the mode", mode=then) == "mode"


@scenario("A test names a real service", "A combination test names a real service")
@pytest.mark.parametrize("kind", ["world", "combination"])
@pytest.mark.parametrize("role", ["approval", "factory", "enrollment", "evidence", "domain", "rings"])
def test_a_part_without_an_identity_of_this_run_stops_the_start(request, role, kind):
    w = request.getfixturevalue(kind)(start=False)
    w.parts.all[role].always("identity", "stranger")
    assert refused(w, "another test run|did not issue") == f"parts.{role}"


def test_a_silent_part_stops_the_start(world):
    w = world(start=False)
    w.parts.domain.always("identity", "silent")
    assert refused(w, "no identity") == "parts.domain"


def test_a_part_under_another_name_stops_the_start(world):
    w = world(start=False)
    parts = w.settings["parts"] | {"factory": w.settings["parts"]["factory"] | {"name": "somebody"}}
    assert refused(w, "somebody else", parts=parts) == "parts.factory"


def test_a_part_that_plays_two_roles_stops_the_start(world):
    w = world(start=False)
    parts = w.settings["parts"] | {"domain": w.settings["parts"]["factory"]}
    assert refused(w, "somebody else", parts=parts) == "parts.domain"


@scenario("A part from another test answers")
@pytest.mark.parametrize("role, call", [
    ("approval", "approval"), ("approval", "claim"), ("rings", "ring"), ("rings", "machine"), ("rings", "release"),
    ("evidence", "machine"), ("factory", "profile"), ("enrollment", "lease"), ("factory", "sign_out"),
])
def test_an_answer_from_another_run_is_not_used(world, role, call):
    w = world()
    w.parts.all[role].always(call, "stranger")
    w.submit()
    w.work(2)
    for machine in w.machines.values():
        machine.go(rounds=2)
    w.work(2)
    assert w.observer.counts()["starts"] == 0 and not w.observer.releases


@scenario("A test is given a key")
@pytest.mark.parametrize("name", ["signing_key", "key", "private_key"])
def test_a_supplied_signing_key_is_refused(world, name):
    w = world(start=False)
    assert refused(w, "takes none", **{name: "00" * 32}) == name


@scenario("The service restarts within a run")
def test_a_permit_from_before_a_restart_counts(world):
    w = world()
    job = w.job()
    machine = w.holder(job)
    entry = machine.take()
    w.restart()
    assert machine.redeem(entry)["do"] == "ask again"
    machine.go(entry)
    assert w.observer.starts[job] == 1


@scenario("The database belongs to something else")
def test_a_foreign_database_is_refused_and_not_changed(world, server):
    w = world(start=False)
    w.start()
    w.service.close()
    other = world(start=False)
    before = tables(server, w.database)
    assert refused(other, "do not belong", database=server.dsn(w.database)) == "database"
    assert tables(server, w.database) == before


def test_a_database_with_other_records_is_refused_and_not_changed(world, server):
    import psycopg

    w = world(start=False)
    for statement in ("CREATE TABLE notes (text text)", "CREATE TABLE run (one int)", "CREATE SCHEMA more CREATE TABLE x (y int)"):
        name = server.create()
        with psycopg.connect(server.dsn(name), autocommit=True) as conn:
            conn.execute(statement)
        before = tables(server, name)
        assert refused(w, "do not belong", database=server.dsn(name)) == "database"
        assert tables(server, name) == before
        server.drop(name)


def tables(server, name):
    import psycopg

    with psycopg.connect(server.dsn(name), autocommit=True) as conn:
        return conn.execute(
            "SELECT schemaname, relname, n_tup_ins, n_tup_upd, n_tup_del FROM pg_stat_user_tables ORDER BY 1, 2"
        ).fetchall()


def test_a_second_service_on_one_database_is_refused(world):
    w = world()
    first = w.service
    try:
        assert refused(w, "another service") == "database"
    finally:
        w.service = first


@scenario("A setting would allow more")
@pytest.mark.parametrize("name, value", [("offline_minutes", 61), ("evidence_days", 31), ("update_days", 8), ("choices", 4)])
def test_a_wider_limit_is_refused(world, name, value):
    w = world(start=False)
    assert refused(w, "at most", limits={name: value}) == f"limits.{name}"


@scenario("The offline limit is too short")
@pytest.mark.parametrize("minutes", [4, 1])
def test_an_offline_limit_that_ends_healthy_jobs_is_refused(world, minutes):
    w = world(start=False)
    assert refused(w, "at least 5", limits={"offline_minutes": minutes}) == "limits.offline_minutes"
    assert w.start(limits={"offline_minutes": 5})


@scenario("The journal marks are gone")
@pytest.mark.parametrize("what, named", [("one", "the journal mark of m1"), ("all", "the journal marks of the machines")])
def test_a_missing_journal_mark_stops_the_start(world, what, named):
    w = world()
    w.service.close()
    folder = w.folder / "state" / "journals"
    if what == "one":
        (folder / "m1.json").unlink()
    else:
        shutil.rmtree(folder)
    assert refused(w, named) == "state"
    assert not folder.exists() or not (folder / "m1.json").exists(), "nothing is put in its place"


def test_a_machine_that_never_called_needs_no_journal_mark(world):
    w = world(start=False)
    w.start()
    w.machines["m2"].health()
    w.restart()
    assert w.machines["m1"].health()["class"] == "accepted"


@pytest.mark.parametrize("change, setting", [
    ({"extra": 1}, "extra"), ({"limits": {"offline": 5}}, "limits.offline"), ({"owner": None}, "owner"),
    ({"machines": [{"machine": "m1", "kind": "plan9"}]}, "launchers.plan9"),
    ({"machines": [{"machine": "m1", "kind": "linux"}] * 2}, "machines"),
    ({"charge": {"work": [1, 1, 1, 2], "overhead": [0, 0, 0, 0]}}, "charge"),
])
def test_unknown_or_wrong_settings_are_named(world, change, setting):
    w = world(start=False)
    assert refused(w, None, **change) == setting


def test_settings_that_are_no_object_are_refused():
    with pytest.raises(NotStarted):
        load([])


def test_a_refused_start_leaves_an_empty_database(world, server):
    w = world(start=False)
    refused(w, None, mode="real-work")
    assert tables(server, w.database) == []


def test_a_run_table_in_another_schema_is_named(world):
    w = world(start=False)
    with psycopg.connect(w.server.dsn(w.database)) as conn:
        conn.execute("CREATE SCHEMA other")
        conn.execute("CREATE TABLE other.run (run text)")
    with pytest.raises(NotStarted, match="database"):
        w.start()


def test_the_service_itself_refuses_another_mode_and_another_clock(world, combination):
    """Not only the settings file: a program that starts the service directly gets the same answer."""
    from dataclasses import replace

    from omnigate.service.app import Service

    w = world(start=False)
    with pytest.raises(NotStarted, match="starts only as") as fault:
        Service(replace(load(w.settings), mode="real-work"), clock=w.clock)
    assert fault.value.setting == "mode"
    c = combination(start=False)
    with pytest.raises(NotStarted, match="real clock") as fault:
        Service(load(c.settings), clock=w.clock)
    assert fault.value.setting == "parts.clock"


# The service itself is left out here. What counts is the moment between its first line and its waiting.
MANY_ENDS = """
import os, random, signal, sys, threading, time
from omnigate.service import __main__ as program

class Nothing:
    port, mode, public = 1, "standalone-test", b""
    def __init__(self, *_):
        pass
    def stop(self):
        pass

class Asked(Nothing):
    def __init__(self, *_):
        def ask():
            until = time.perf_counter() + random.random() * 0.0004
            while time.perf_counter() < until:
                pass
            os.kill(os.getpid(), signal.SIGTERM)
        self.thread = threading.Thread(target=ask)
        self.thread.start()
    def stop(self):
        self.thread.join()

program.load, program.Service, program.Running = Nothing, Nothing, Asked
sys.setswitchinterval(0.000005)
for _ in range(int(sys.argv[2])):
    assert program.main(["serve", "--settings", sys.argv[1]]) == 0
"""


def test_a_signal_is_heard_at_every_moment(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({}))
    run = [sys.executable, "-c", MANY_ENDS, str(settings), "4000"]
    # A program that did not hear it would wait for ever.
    done = subprocess.run(run, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=40)
    assert done.returncode == 0, done.stderr[-2000:]
