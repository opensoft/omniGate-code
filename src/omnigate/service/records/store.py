"""One change at a time, stored before anything leaves.

`change()` takes the shared lock, then the next number, and moves the mark after the
commit. Whoever calls it sends an answer or a request only after the block has ended.
"""

from contextlib import contextmanager
from importlib.resources import files
from threading import Lock, RLock, local

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

ONE_CHANGE = 0x6F6D6E69  # "omni"
ONE_SERVICE = ONE_CHANGE + 1


class Restored(Exception):
    """The database is not the one that the mark belongs to."""


class Busy(Exception):
    """Another service already uses this database."""


def value(item):
    return Jsonb(item) if isinstance(item, dict) else item


class Rows:
    """Short forms for the few statements that the service needs."""

    def __init__(self, conn, run):
        self.conn = conn
        self.run = run

    def all(self, query, *args):
        return self.conn.execute(query, args).fetchall()

    def one(self, query, *args):
        return self.conn.execute(query, args).fetchone()


class Change(Rows):
    def __init__(self, conn, run, at):
        super().__init__(conn, run)
        self.number = run["change"]
        self.at = at

    def add(self, table, **row):
        names = ", ".join(row)
        marks = ", ".join(["%s"] * len(row))
        return self.conn.execute(
            f"INSERT INTO {table} ({names}) VALUES ({marks}) RETURNING *", [value(v) for v in row.values()]
        ).fetchone()

    def set(self, table, where, **row):
        """Change exactly the named row. Anything else is a fault of the program."""
        names = ", ".join(f"{k} = %s" for k in row)
        keys = " AND ".join(f"{k} = %s" for k in where)
        done = self.conn.execute(
            f"UPDATE {table} SET {names} WHERE {keys} RETURNING *",
            [value(v) for v in (*row.values(), *where.values())],
        ).fetchall()
        if len(done) != 1:
            raise LookupError(f"{table} {where}: {len(done)} rows")
        return done[0]

    def event(self, kind, who=None, job=None, number=None, machine=None, **body):
        self.add(
            "events", change=self.number, at=self.at, kind=kind, who=who, job=job,
            number=number, machine=machine, body=body,
        )

    def send(self, part, call, key, body, job=None, number=None):
        """Store a call that another part must receive. It is repeated until confirmed."""
        self.conn.execute(
            "INSERT INTO messages (part, call, key, body, job, number) VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (part, call, key) DO NOTHING",
            [part, call, key, Jsonb(body), job, number],
        )


class Store:
    def __init__(self, dsn, mark, clock):
        self.dsn = dsn
        self.mark = mark
        self.clock = clock
        self.idle = []
        self.lock = Lock()
        self.one = RLock()  # held until the mark has moved, which the database cannot know
        self.guard = None
        self.mine = local()

    @contextmanager
    def pinned(self):
        """All that one request or one step reads and changes belongs to one recovery.

        What it read or asked before another recovery says nothing about the records after it.
        """
        before = getattr(self.mine, "recovery", None)
        self.mine.recovery = self.mark.recovery
        try:
            yield
        finally:
            self.mine.recovery = before

    def connect(self):
        return psycopg.connect(self.dsn, row_factory=dict_row, autocommit=True)

    def alone(self):
        """Two services on one database would each move a mark of their own."""
        guard = self.connect()
        if not guard.execute("SELECT pg_try_advisory_lock(%s) AS mine", [ONE_SERVICE]).fetchone()["mine"]:
            guard.close()
            raise Busy
        self.guard = guard

    def close(self):
        with self.lock:
            idle, self.idle = self.idle, []
            guard, self.guard = self.guard, None
        for conn in [*idle, *([guard] if guard else [])]:
            conn.close()

    @contextmanager
    def connection(self):
        with self.lock:
            conn = self.idle.pop() if self.idle else None
        if conn is not None:
            try:
                conn.execute("SELECT 1")
            except psycopg.OperationalError:
                conn.close()
                conn = None
        conn = conn or self.connect()
        try:
            yield conn
        except BaseException:
            conn.close()
            raise
        with self.lock:
            self.idle.append(conn)

    @contextmanager
    def change(self):
        with self.one, self.connection() as conn:
            with conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(%s)", [ONE_CHANGE])
                run = conn.execute("UPDATE run SET change = change + 1 RETURNING *").fetchone()
                self.check(run)
                # Only now, because waiting for the lock takes time too.
                yield Change(conn, run, self.clock.now())
            self.committed(run)

    def check(self, run):
        """The next number is always above the mark, unless someone put a copy in place."""
        mark = self.mark
        if run["run"] != mark.run or run["recovery"] != mark.recovery or run["change"] <= (mark.change or 0):
            raise Restored
        self.same(run)

    def same(self, run):
        """Another request may have noticed a restore first. Then the numbers agree, and the pin does not."""
        if getattr(self.mine, "recovery", None) not in (None, run["recovery"]):
            raise Restored

    def committed(self, run):
        self.mark.move(run["change"])

    @contextmanager
    def read(self):
        """One unchanging view of the records."""
        with self.connection() as conn, conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            run = conn.execute("SELECT * FROM run").fetchone()
            self.settle(run)
            self.same(run)
            yield Rows(conn, run)

    def settle(self, run):
        """Whoever reads a change may act on it, so its mark moves first. An older database is a restored one."""
        mark = self.mark
        if (run["run"], run["recovery"], run["change"]) == (mark.run, mark.recovery, mark.change):
            return
        with self.one:
            # No change of this service is on its way now, so both sides have to agree.
            with self.connection() as conn:
                now = conn.execute("SELECT * FROM run").fetchone()
            if now["run"] != mark.run or now["recovery"] != mark.recovery or now["change"] < (mark.change or 0):
                raise Restored
            mark.move(now["change"])


def schema(mode):
    return files(__package__).joinpath("schema.sql").read_text().replace("{mode}", mode)
