"""What has to hold before the service starts, and how it notices a restored database."""

import psycopg

from .identity import Stranger
from .ports import Refused, Silent
from .records.store import ONE_CHANGE, Busy, schema, value
from .settings import NotStarted

TABLES = """
SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg_toast%%'
"""


class Foreign(Exception):
    """The database in place belongs to another test run. Nothing is written to it."""


def identities(parts):
    """Each part named in the settings proves that it belongs to this test run."""
    for setting, part in parts:
        try:
            part.identity()
        except Stranger as fault:
            raise NotStarted(setting, str(fault)) from fault
        except (Silent, Refused) as fault:
            raise NotStarted(setting, f"it proves no identity of this test run ({fault})") from fault


def database(settings, store, mark, journals):
    """Bind an empty database at the first start, and refuse one that belongs elsewhere."""
    if mark.run is not None and mark.run != settings.run:
        raise NotStarted("state", "this folder belongs to another test run")
    try:
        with store.connection() as conn:
            tables = {row["relname"] for row in conn.execute(TABLES)}
            if tables:
                found = conn.execute("SELECT * FROM run").fetchone() if "run" in tables else None
                if found is None or found.get("run") != settings.run:
                    raise NotStarted("database", "it holds records that do not belong to this test run")
                if found["mode"] != settings.mode:
                    raise NotStarted("mode", f"the records of this test run were made in the mode {found['mode']!r}")
                called = [row["machine"] for row in conn.execute("SELECT machine FROM machines WHERE called ORDER BY machine")]
    except (psycopg.errors.UndefinedColumn, psycopg.errors.UndefinedTable) as fault:
        raise NotStarted("database", "it holds records that do not belong to this test run") from fault
    except psycopg.OperationalError as fault:
        raise NotStarted("database", "it cannot be reached") from fault
    if tables and mark.recovery is None:
        raise NotStarted("state", "the recovery number of these records is missing")
    if mark.recovery is not None and mark.key() is None:
        raise NotStarted("state", "the signing key of this test run is missing")
    if tables:
        gone = journals.missing(called)
        if gone:
            raise NotStarted("state", f"{gone}, so nobody could notice a machine that was set back")
    try:
        store.alone()
    except Busy as fault:
        raise NotStarted("database", "another service already uses it") from fault
    if mark.recovery is None:
        mark.make_key()
        mark.raise_to(settings.run, 1)
        mark.move(0)
    if not tables:
        journals.make()
        with store.connection() as conn, conn.transaction():
            conn.execute(schema(settings.mode))
            conn.execute("INSERT INTO run (run, recovery) VALUES (%s, %s)", [settings.run, mark.recovery])


def restored(store, mark):
    """Why this database is not the one that the mark belongs to. None when it is."""
    with store.connection() as conn:
        run = conn.execute("SELECT * FROM run").fetchone()
    if run["recovery"] != mark.recovery:
        return "the two recovery numbers differ"
    if mark.change is None:
        if run["change"]:
            return "the mark is missing"
        mark.move(0)  # the very first start ended before it was written
    if run["change"] < mark.change:
        return "the database is older than the mark"
    return None


def recover(store, mark, clock, why):
    """Freeze and raise the number. Outside the database first, then in it with the freeze.

    A stop in between leaves two different numbers, and the next start freezes again.
    """
    at = clock.now()
    with store.one, store.connection() as conn:
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", [ONE_CHANGE])
            run = conn.execute("SELECT * FROM run").fetchone()
            if run["run"] != mark.run:
                raise Foreign
            number = max(run["recovery"], mark.recovery) + 1
            mark.raise_to(mark.run, number)
            done = conn.execute(
                "UPDATE run SET change = change + 1, recovery = %s, recovering = true, "
                "compared = false, recovered = change + 1 RETURNING change",
                [number],
            ).fetchone()
            conn.execute("UPDATE machines SET compared = false, lost = false, confirmed = false, journal = NULL")
            conn.execute(
                "INSERT INTO events (change, at, kind, body) VALUES (%s, %s, 'recovery', %s)",
                [done["change"], at, value({"why": why, "recovery": number})],
            )
        mark.restart(done["change"])
    return number
