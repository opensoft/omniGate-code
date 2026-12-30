"""A throwaway PostgreSQL server for one test run, on a local socket only."""

import os
import shutil
import subprocess
import tempfile
from itertools import count
from pathlib import Path

import psycopg
from psycopg import sql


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
        self.names = count(1)

    def __enter__(self):
        self.bin = programs()
        self.root = Path(tempfile.mkdtemp(prefix="omnigate-pg-"))
        MADE.append(self.root)
        data = self.root / "data"
        env = {k: v for k, v in os.environ.items() if not k.startswith("PG")}
        try:
            subprocess.run(
                [self.bin / "initdb", "-D", data, "-U", "omnigate", "-A", "trust", "-E", "UTF8", "--no-sync", "--locale=C"],
                check=True, capture_output=True, env=env,
            )
            # Nothing in this server has to survive the test run. Durability is tested by
            # stopping the service and by restoring copies, not by a power failure.
            options = (
                f"-c listen_addresses='' -c unix_socket_directories='{self.root}' "
                "-c fsync=off -c synchronous_commit=off -c full_page_writes=off -c max_connections=200"
            )
            subprocess.run(
                [self.bin / "pg_ctl", "-D", data, "-l", self.root / "log", "-w", "-t", "30", "-o", options, "start"],
                check=True, capture_output=True, env=env,
            )
        except subprocess.CalledProcessError as fault:
            shutil.rmtree(self.root, ignore_errors=True)
            raise RuntimeError(f"PostgreSQL did not start: {fault.stderr.decode()}") from fault
        PROGRAMS.append(int((data / "postmaster.pid").read_text().split()[0]))
        self.admin = psycopg.connect(self.dsn("postgres"), autocommit=True)
        return self

    def __exit__(self, *_):
        self.admin.close()
        subprocess.run(
            [self.bin / "pg_ctl", "-D", self.root / "data", "-m", "immediate", "-w", "stop"],
            check=False, capture_output=True,
        )
        shutil.rmtree(self.root, ignore_errors=True)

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
        """A backup: a second database with the present records of the first."""
        saved = f"t{next(self.names)}"
        self.cut(name)
        self._run("CREATE DATABASE {} TEMPLATE {}", saved, name)
        return saved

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
