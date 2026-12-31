"""A throwaway PostgreSQL server for one test run, on a local socket only."""

import os
import shutil
import subprocess
import tempfile
from itertools import count
from pathlib import Path

import psycopg
from psycopg import sql

from . import ending


def programs():
    """The newest installed PostgreSQL that has a server, not only a client."""
    chosen = os.environ.get("OMNIGATE_TEST_PG_BIN")
    found = [Path(chosen)] if chosen else []
    if not chosen:
        roots = [p for p in Path("/usr/lib/postgresql").glob("*/bin") if p.parent.name.isdigit()]
        found = sorted(roots, key=lambda p: int(p.parent.name), reverse=True)
        on_path = shutil.which("initdb")
        found += [Path(on_path).parent] if on_path else []
    for path in found:
        if (path / "initdb").is_file() and (path / "postgres").is_file():
            return path
    raise RuntimeError(
        "The tests need a PostgreSQL server. Install one, or name its folder in OMNIGATE_TEST_PG_BIN."
    )


MADE = []       # the folder of each server, so that a run can show that nothing remains
PROGRAMS = []   # the process of each server


def running():
    """How many of these servers still run."""
    return sum(Path(f"/proc/{pid}").exists() for pid in PROGRAMS)


class Server:
    """Start with `with Server() as server`. Everything is deleted at the end."""

    def __init__(self):
        self.names, self.admin, self.root = count(1), None, None

    def __enter__(self):
        self.bin = programs()
        try:
            with ending.whole():    # a server that is half started cannot be stopped
                self.begin()
        except BaseException:
            self.__exit__()
            raise
        return self

    def begin(self):
        self.root = Path(tempfile.mkdtemp(prefix="omnigate-pg-"))
        MADE.append(self.root)
        self.data = self.root / "data"
        self.run("initdb", "-D", self.data, "-U", "omnigate", "-A", "trust", "-E", "UTF8", "--no-sync", "--locale=C")
        # Nothing in this server has to survive the test run. Durability is tested by
        # stopping the service and by restoring copies, not by a power failure.
        options = (
            f"-c listen_addresses='' -c unix_socket_directories='{self.root}' "
            "-c fsync=off -c synchronous_commit=off -c full_page_writes=off -c max_connections=200"
        )
        self.run("pg_ctl", "-D", self.data, "-l", self.root / "log", "-w", "-t", "30", "-o", options, "start")
        self.program = int((self.data / "postmaster.pid").read_text().split()[0])
        PROGRAMS.append(self.program)
        self.admin = psycopg.connect(self.dsn("postgres"), autocommit=True)

    def __exit__(self, *_):
        ending.last()
        if self.root is None:
            return
        try:
            if self.admin:
                self.admin.close()
        finally:
            if (self.data / "postmaster.pid").exists():
                subprocess.run([self.bin / "pg_ctl", "-D", self.data, "-m", "immediate", "-w", "stop"], check=False, capture_output=True)
            shutil.rmtree(self.root, ignore_errors=True)

    def run(self, name, *words):
        """One program of PostgreSQL. In a session of its own, Ctrl+C in a terminal does not reach it."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        done = subprocess.run([self.bin / name, *words], capture_output=True, env=env, start_new_session=True)
        if done.returncode:
            raise RuntimeError(f"PostgreSQL did not start: {done.stderr.decode(errors='replace')}")

    def dsn(self, name):
        return f"host={self.root} user=omnigate dbname={name}"

    def _run(self, statement, *names):
        self.admin.execute(sql.SQL(statement).format(*map(sql.Identifier, names)))

    def create(self):
        """A new empty database. Returns its name."""
        name = f"t{next(self.names)}"
        self._run("CREATE DATABASE {} TEMPLATE template0", name)
        return name

    def copy(self, name):
        """A backup: a second database with the present records of the first.

        PostgreSQL copies a database only while nobody is connected to it. The service may still work
        and would come back at once, so until the copy is made nobody gets in.
        """
        saved = f"t{next(self.names)}"
        self._run("ALTER DATABASE {} ALLOW_CONNECTIONS false", name)
        try:
            for last in (False, False, True):
                self.cut(name)
                try:
                    self._run("CREATE DATABASE {} TEMPLATE {}", saved, name)
                    return saved
                except psycopg.errors.ObjectInUse:  # somebody was half in already
                    if last:
                        raise
        finally:
            self._run("ALTER DATABASE {} ALLOW_CONNECTIONS true", name)

    def restore(self, name, saved):
        """Put an earlier copy in the place of a database. The copy stays usable."""
        self.drop(name)
        self.cut(saved)
        self._run("CREATE DATABASE {} TEMPLATE {}", name, saved)

    def drop(self, name):
        self._run("DROP DATABASE IF EXISTS {} WITH (FORCE)", name)

    def cut(self, name):
        """End every connection to a database, as a failing network would."""
        self.admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
            [name],
        )
