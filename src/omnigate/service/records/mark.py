"""What the service keeps outside the database and its backups.

Three files: the recovery number with the test run, the mark with the number of the last
change, and the signing key. A database that is older than the mark was restored.

Beside them stands one file for each machine with its newest journal mark. A machine that no
longer knows this journal mark was set back.
"""

import json
import os
from pathlib import Path
from threading import Lock

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def write(path, raw):
    """Replace a file in one step, so that a crash leaves the old one or the new one."""
    part = path.with_name(path.name + ".part")
    handle = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(handle, raw)
        os.fsync(handle)
    finally:
        os.close(handle)
    os.replace(part, path)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)


def read(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


class Mark:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.lock = Lock()
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        saved = read(self.folder / "recovery.json")
        found = json.loads(saved) if saved else {}
        self.run = found.get("run")
        self.recovery = found.get("recovery")
        saved = read(self.folder / "mark.json")
        self.change = json.loads(saved)["change"] if saved else None

    def raise_to(self, run, recovery):
        write(self.folder / "recovery.json", json.dumps({"run": run, "recovery": recovery}).encode())
        self.run, self.recovery = run, recovery

    def move(self, change):
        """Forward only. Two changes may arrive here in the wrong order."""
        with self.lock:
            if self.change is None or change > self.change:
                self._put(change)

    def restart(self, change):
        """After a recovery the numbers go on from the restored database."""
        with self.lock:
            self._put(change)

    def _put(self, change):
        write(self.folder / "mark.json", json.dumps({"change": change}).encode())
        self.change = change

    def make_key(self):
        """At the first start only. A file that already lies here was supplied, so it is replaced."""
        write(self.folder / "signing.key", Ed25519PrivateKey.generate().private_bytes_raw())

    def key(self):
        """The signing key of this test run. None when it is missing or damaged."""
        raw = read(self.folder / "signing.key")
        return Ed25519PrivateKey.from_private_bytes(raw) if raw and len(raw) == 32 else None


LOST = "lost"   # stands in place of a journal mark that the service never had


class Journals:
    """The newest journal mark of each machine: a digest, or the word `lost`. None when there is none."""

    def __init__(self, folder):
        self.folder = Path(folder) / "journals"
        self.lock = Lock()
        self.newest = {
            file.stem: json.loads(file.read_bytes())["journal"] for file in self.folder.glob("*.json")
        } if self.folder.is_dir() else {}

    def make(self):
        self.folder.mkdir(mode=0o700, exist_ok=True)

    def missing(self, called):
        """What is missing here although the database shows calls. None when nothing is."""
        if not self.folder.is_dir():
            return "the journal marks of the machines are missing"
        gone = [name for name in called if name not in self.newest]
        return f"the journal mark of {gone[0]} is missing" if gone else None

    def of(self, machine):
        return self.newest.get(machine)

    def keep(self, machine, known, newest):
        """Store the newest one, but only for a machine that names what is here. Returns what was here."""
        with self.lock:
            here = self.newest.get(machine)
            if here == known and here != newest:
                write(self.folder / f"{machine}.json", json.dumps({"journal": newest}).encode())
                self.newest[machine] = newest
            return here
