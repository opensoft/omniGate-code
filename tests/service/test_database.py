"""The tests use a real PostgreSQL server that belongs to this run alone."""

import psycopg


def test_each_test_gets_an_empty_database(server, database):
    with psycopg.connect(server.dsn(database)) as conn:
        assert conn.execute("SELECT count(*) FROM pg_class WHERE relnamespace = 'public'::regnamespace").fetchone() == (0,)
        assert conn.execute("SHOW listen_addresses").fetchone() == ("",)


def test_a_copy_brings_back_the_earlier_records(server, database):
    with psycopg.connect(server.dsn(database), autocommit=True) as conn:
        conn.execute("CREATE TABLE n (v int)")
        conn.execute("INSERT INTO n VALUES (1)")
    saved = server.copy(database)
    with psycopg.connect(server.dsn(database), autocommit=True) as conn:
        conn.execute("UPDATE n SET v = 2")
    server.restore(database, saved)
    with psycopg.connect(server.dsn(database)) as conn:
        assert conn.execute("SELECT v FROM n").fetchall() == [(1,)]
    server.drop(saved)
