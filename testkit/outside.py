"""The same made-up factory around a service that runs as a program of its own.

Nothing here reaches into the service. It is started with `omnigate serve`, every call goes
over HTTP and its work goes on by itself.
"""

import json
import subprocess
import sys
import time
from http.client import HTTPConnection

import psycopg
from psycopg.rows import dict_row

from omnigate.service import canonical

from .world import World


PROGRAMS = []   # every program that was started, so that a run can show that none remains


class NoStart(Exception):
    """The program ended before it listened. The text is what it said."""


class Outside(World):
    command = ["-m", "omnigate.service"]

    def make(self, **changes):
        settings = super().make(**changes)
        settings["parts"]["clock"] = {"url": self.parts.url("clock"), "name": self.parts.clock.name}
        return settings | changes

    def start(self, **changes):
        file = self.folder / "settings.json"
        file.write_text(json.dumps(self.settings | changes))
        self.program = subprocess.Popen(
            [sys.executable, *self.command, "serve", "--settings", str(file)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        PROGRAMS.append(self.program)
        line = self.program.stdout.readline()
        if not line:
            raise NoStart(self.program.communicate(timeout=10)[1])
        said = json.loads(line)
        self.port = said["listens"]
        self.tell_key(said["key"])
        self.service = self
        return self

    def kill(self):
        """End the program at once, as a crash would."""
        self.program.kill()
        self.program.communicate(timeout=10)

    def restart(self, **changes):
        self.kill()
        return self.start(**changes)

    def quit(self):
        """A program that runs is asked to end, also when it never said that it listens."""
        program = getattr(self, "program", None)
        if program and program.poll() is None:
            program.terminate()
            program.communicate(timeout=20)
        self.service = None

    def send(self, way, operation, token, body):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            conn.request("POST", f"/{way}/{operation}", canonical.write(body or {}), {"Authorization": f"Bearer {token}"})
            got = conn.getresponse()
            return got.status, canonical.read(got.read())
        finally:
            conn.close()

    def ask(self, way, operation, body=None, who=None):
        return self.send(way, operation, (who or self.people[way]).token, body)

    def host(self, machine, operation, body):
        return self.send("host", operation, machine.token, body)

    def work(self, passes=1):
        """The program works by itself. This only gives it the time for some passes."""
        time.sleep(0.12 * passes)

    def rows(self, query, *args):
        with psycopg.connect(self.server.dsn(self.database), row_factory=dict_row, autocommit=True) as conn:
            return conn.execute(query, args).fetchall()
