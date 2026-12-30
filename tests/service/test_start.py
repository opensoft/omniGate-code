"""The service starts for a standalone test only, or it says which setting is wrong."""

import psycopg
import pytest

from omnigate.service.settings import NotStarted, load

scenario = pytest.mark.scenario


def refused(w, match, **changes):
    with pytest.raises(NotStarted, match=match) as fault:
        w.start(**changes)
    return fault.value.setting


@scenario("The settings ask for real work")
@pytest.mark.parametrize("mode", ["real-work", "combination-test", "", None])
def test_every_other_mode_is_refused(world, mode):
    w = world(start=False)
    assert refused(w, "starts only as 'standalone-test'", mode=mode) == "mode"


def test_the_mode_stands_in_every_permit_and_record(world):
    w = world()
    w.job()
    assert w.rows("SELECT body->>'mode' AS mode FROM permits") == [{"mode": "standalone-test"}]
    assert {r["mode"] for r in w.rows("SELECT mode FROM events")} == {"standalone-test"}


@scenario("A test names a real service")
@pytest.mark.parametrize("role", ["approval", "factory", "enrollment", "evidence", "domain", "rings"])
def test_a_part_without_an_identity_of_this_run_stops_the_start(world, role):
    w = world(start=False)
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
