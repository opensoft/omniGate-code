"""The made-up machine as a program of its own: `python -m testkit.alone --setup FILE --starts FILE`.

It knows its set-up file and what the service answers, and nothing else. Each start is one line in the
file of starts. It takes one job after the other until it is ended, until `--jobs` have ended, or until
nobody has answered for `--patience` seconds.
"""

import argparse
import json
import os
import sys
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import urlsplit

from omnigate.service import canonical, formats, moments

from .machine import Lost, Machine


class Starts:
    """In place of the observer. This machine only writes down what it starts."""

    def __init__(self, file):
        self.file = Path(file)

    def start(self, job, number, machine, worker, copy):
        with self.file.open("a") as out:
            out.write(json.dumps({"job": job, "number": number, "machine": machine, "worker": worker, "copy": copy}) + "\n")
            out.flush()
            os.fsync(out.fileno())

    def end(self, job, number):
        pass

    def answer(self, operation, body, status, said):
        pass


def over(url, token, seconds=30):
    """Calls over the network. A call without an answer may have arrived or not."""
    where = urlsplit(url)

    def send(operation, body):
        conn = HTTPConnection(where.hostname, where.port, timeout=seconds)
        try:
            conn.request("POST", f"/host/{operation}", canonical.write(body), {"Authorization": f"Bearer {token}"})
            got = conn.getresponse()
            return got.status, canonical.read(got.read())
        except (OSError, HTTPException, canonical.Malformed) as fault:
            raise Lost(operation) from fault
        finally:
            conn.close()
    return send


def work(machine, jobs=None, every=1.0, pause=0.1, patience=float("inf")):
    """One slot: report health, take a launch, and go on with it until its end is reported."""
    entry, ended, reported, heard = None, 0, 0.0, time.monotonic()
    while jobs is None or ended < jobs:
        try:
            if machine.gone:
                machine.send("journal", {"call": {"lost": True}})
                return ended        # a loss is final here
            if time.monotonic() - reported >= every:
                said = machine.health()
                reported = time.monotonic()
                if said.get("send") == "journal":
                    machine.send_journal()
                for row in said.get("attempts", []):
                    if entry and (row["job"], row["number"], row["do"]) == (entry["job"], entry["number"], "stop"):
                        machine.close(entry, ended_by="an order from omniGate to stop")
            if entry is None:
                entry = machine.take()
            elif machine.go_on(entry):
                entry, ended = None, ended + 1
            heard = time.monotonic()
        except Lost:
            if time.monotonic() - heard > patience:
                raise
        time.sleep(pause)
    return ended


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m testkit.alone", description=__doc__)
    parser.add_argument("--setup", required=True, help="the set-up file")
    parser.add_argument("--starts", required=True, help="where to write down each start")
    parser.add_argument("--jobs", type=int, help="end after this many attempts")
    parser.add_argument("--every", type=float, default=1.0, help="seconds between two health reports")
    parser.add_argument("--patience", type=float, default=300, help="end when nobody has answered for so many seconds")
    given = parser.parse_args(argv)
    setup = canonical.read(Path(given.setup).read_bytes())
    wrong = formats.problem("machine", setup)
    if wrong:
        print(f"the machine did not start: {wrong[0]}: {wrong[1]}", file=sys.stderr)
        return 2
    machine = Machine(setup, over(setup["service"]["url"], setup["machine"]["token"]), moments.System(), Starts(given.starts))
    try:
        work(machine, given.jobs, given.every, patience=given.patience)
    except Lost:
        print(f"nobody has answered at {setup['service']['url']} for {given.patience:g} seconds", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
