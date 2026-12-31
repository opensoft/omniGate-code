"""PROVISIONAL. A made-up machine with its own journal, worker copies and one fixed command.

It behaves as the source rules ask of the machine side. A test calls its steps one by one,
or lets it go through a whole job. Nothing real runs: a start is one count of the observer.

It has what a real machine has and no more: its set-up file, the answers of the service, a
clock and its own journal.
"""

import secrets
from copy import deepcopy

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from omnigate.service import canonical
from omnigate.service.identity import sign, signed

OTHER = "other journal mark"


class Lost(Exception):
    """The answer of the service did not arrive. A test may let `answer` arrive later."""

    def __init__(self, operation, *answer):
        super().__init__(operation)
        self.answer = answer


class Machine:
    def __init__(self, setup, send, clock, observer, wait=lambda: None):
        """`send` takes an operation and a request, and gives the status and the answer."""
        self.setup, self.send, self.clock, self.observer, self.wait = setup, send, clock, observer, wait
        self.name, self.kind = setup["machine"]["name"], setup["machine"]["kind"]
        self.token = setup["machine"]["token"]
        self.key = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(setup["machine"]["key"]))
        self.copies = [{k: c[k] for k in ("worker", "version", "copy", "profile")} for c in setup["copies"]]
        self.bindings = {(c["worker"], c["copy"]): c["binding"] for c in setup["copies"]}
        self.executor = setup["executor"]
        self.report = {"online": True, "idle": True, "battery": False, "enforced": True} | setup["limits"]
        self.launches = []
        self.lose = []              # the answers to these operations are lost, in this order
        self.refused = []
        self.begin()

    # What the machine keeps

    def begin(self):
        """A new journal with its first line."""
        self.journal = {}           # by job and number: what this machine did
        self.marks = []             # the digest of each line, the oldest first
        self.known = None           # the journal mark that the service has, as far as this machine knows
        self.gone = False           # the journal does not fit the service's journal mark
        self.write("the set-up file was accepted")

    def write(self, what, **more):
        """One line. It holds the digest of the line before it and a new one-time value."""
        line = {"before": self.marks[-1] if self.marks else None, "value": secrets.token_hex(8), "what": what, **more}
        self.marks.append(canonical.digest(line))

    def save(self):
        """The disk of this machine as it is now."""
        return deepcopy((self.journal, self.marks, self.known, self.launches))

    def set_back(self, saved):
        self.journal, self.marks, self.known, self.launches = deepcopy(saved)
        for entry in self.journal.values():
            # After "about to start", nobody can know whether the start followed. So it never follows now.
            entry["unsure"] = entry.get("unsure") or bool(entry.get("about"))

    def entry(self, job, number, ring="", profile=""):
        return self.journal.setdefault((job, number), {
            "job": job, "number": number, "ring": ring, "profile": profile, "steps": [], "nonce": None,
            "choice": None, "permit": None, "state": "new", "closed": False, "result": None, "until": None,
        })

    def step(self, entry, name):
        if name not in entry["steps"]:
            entry["steps"].append(name)
            self.write(name, job=entry["job"], number=entry["number"])

    # Talking to the service

    def call(self, operation, body, lose=False):
        for _ in range(3):
            newest = self.marks[-1]
            status, said = self.tell(operation, body, newest, self.known)
            if said.get("class") != OTHER or not self.found(said["journal"]):
                break
        if said.get("class") == OTHER:
            # The machine was set back. It says so, and it asks for nothing more.
            self.gone = True
        if lose or (self.lose and self.lose[0] == operation and self.lose.pop(0)):
            raise Lost(operation, status, said)
        if status == 200:
            self.known = newest
        else:
            self.refused.append((operation, said))
        self.renew(said)
        return status, said

    def tell(self, operation, body, newest, known):
        """One request with two journal marks, exactly as given."""
        status, said = self.send(operation, {"marks": {"newest": newest, "known": known}, "call": body})
        self.observer.answer(operation, body, status, said)
        return status, said

    def found(self, mark):
        """Whether the service's journal mark is in this journal. Then only an answer was lost."""
        if mark is None or mark in self.marks:
            self.known = mark
            return True
        return False

    def renew(self, said):
        """An answer may carry a new signed copy of the worker record."""
        for row in said.get("attempts", []):
            entry = self.journal.get((row["job"], row["number"]))
            if entry and row.get("worker_record"):
                entry["until"] = row["worker_record"]["body"]["until"]

    def health(self, start=None, **changes):
        """The report of each minute. `start` is the entry that this machine is about to start."""
        report = self.report | changes | {"at": self.clock.now(), "copies": self.copies}
        attempts = [
            {"job": e["job"], "number": e["number"], "running": e["state"] == "running", "until": e["until"]}
            for e in self.journal.values() if e["state"] in ("released", "running")
        ]
        about = {"start": {"job": start["job"], "number": start["number"]}} if start else {}
        return self.call("health", {"report": report, "attempts": attempts} | about)[1]

    def next(self):
        said = self.call("next", {})[1]
        if said.get("launch"):
            self.receive(said["launch"])
        return said.get("launch")

    def receive(self, launch):
        """A launcher delivered something. Only the service can say whether it counts."""
        self.launches.append((launch["job"], launch["attempt"]))

    def fetch(self, job, number):
        status, said = self.call("permit", {"job": job, "number": number})
        if status != 200:
            return None
        body = said["permit"]["body"]
        public = self.setup["service"]["key"]
        assert public is None or signed(bytes.fromhex(public), body, said["permit"]["signature"]), "not signed by the service"
        entry = self.entry(job, number, body["ring"], body["profile"])
        entry["permit"] = said["permit"]
        return entry

    def proof(self, shown, value, **changes):
        shown = {
            "host": self.name, "lease": self.setup["lease"]["lease"],
            "permit": shown["body"]["permit"], "nonce": value, "at": self.clock.now(),
        } | changes
        return shown | {"signature": sign(self.key, shown)}

    def choose(self, entry, copy=None, executor=None, **changes):
        """The first own copy with the right profile that this machine does not use itself."""
        busy = {
            (e["choice"]["worker"], e["choice"]["copy"]) for e in self.journal.values()
            if e["choice"] and not e["closed"] and e is not entry
        }
        fitting = [
            c for c in self.copies
            if c["profile"] == entry["profile"] and (c["worker"], c["copy"]) not in busy and copy in (None, c["copy"])
        ]
        if not fitting:
            return None
        c = fitting[0]
        return {
            "worker": c["worker"], "version": c["version"], "copy": c["copy"],
            "binding": self.bindings.get((c["worker"], c["copy"]), 1), "executor": dict(executor or self.executor),
        } | changes

    def redeem(self, entry, choice=None, nonce=None, proof=None, lose=False):
        """Show the permit with a choice. A repeat uses the same one-time value again."""
        entry["choice"] = choice or entry["choice"] or self.choose(entry)
        nonce = nonce or entry["nonce"] or "n-" + secrets.token_hex(8)
        if nonce != entry["nonce"]:
            entry["nonce"] = nonce
            self.write("about to show the permit", job=entry["job"], number=entry["number"], nonce=nonce, choice=entry["choice"])
        shown = self.proof(entry["permit"], entry["nonce"]) if proof is None else proof
        return self.redeemed(entry, *self.call(
            "redeem", {"permit": entry["permit"], "proof": shown, "nonce": entry["nonce"], "choice": entry["choice"]}, lose
        ))

    def redeemed(self, entry, status, said):
        """The answer to a redemption is here, at once or late."""
        if said.get("do") == "choose again":
            entry["nonce"], entry["refused"] = None, entry["choice"]
            entry["choice"] = None
        if said.get("start_allowed"):
            entry["unsure"] = True      # the service knows more about this attempt than this journal
        if status == 200 and said["do"] in ("ask again", "start"):
            self.step(entry, "choice accepted")
        if status == 200 and said["do"] == "start" and not entry["closed"] and entry["state"] == "new":
            self.step(entry, "input received")
            entry["state"], entry["input"] = "released", said
            entry["until"] = said["worker_record"]["body"]["until"]
        return said

    # The work

    def ask(self, entry):
        """Say which attempt is about to start. Repeated without a new line until an answer comes."""
        if not entry.get("about"):
            entry["about"] = True
            self.write("about to start", job=entry["job"], number=entry["number"])
        return self.health(start=entry).get("start")

    def start(self, entry):
        """Begin the work once. A closed entry of the journal never starts."""
        if entry["state"] != "released" or entry["closed"]:
            return False
        record = entry["input"]
        if {k: canonical.digest(v) for k, v in record["inputs"].items()} != entry["permit"]["body"]["inputs"]:
            self.close(entry)
            return False
        if entry.get("unsure"):
            self.close(entry)
            return False
        said = self.ask(entry)
        if said is None:
            return False        # no answer about this attempt, so nothing starts
        if (said["job"], said["number"], said["do"]) != (entry["job"], entry["number"], "go on"):
            self.close(entry)
            return False
        self.step(entry, "start allowed")
        return self.run(entry)

    def run(self, entry):
        """The one place where something starts."""
        entry["state"] = "running"
        choice = entry["choice"]
        self.observer.start(entry["job"], entry["number"], self.name, choice["worker"], choice["copy"])
        return True

    def report_start(self, entry):
        self.call("started", {"job": entry["job"], "number": entry["number"]})
        self.step(entry, "start reported")

    def work(self, entry, exit=0, **changes):
        """The made-up command turns its input around. Returns the result to report."""
        said, body = entry["input"], entry["permit"]["body"]
        output = "".join(said["inputs"].values())[::-1] if exit == 0 else "failed"
        entry["state"] = "ended"
        self.observer.end(entry["job"], entry["number"])
        entry["result"] = {
            "attempt": {"job": entry["job"], "number": entry["number"]}, "choice": entry["choice"],
            "source": said["source"], "ring": body["ring"], "profile": body["profile"],
            "actions": said["order"]["actions"], "addresses": said["order"]["addresses"], "scope": said["order"]["scope"],
            "command": said["command"], "inputs": body["inputs"],
            "output": {"digest": canonical.digest(output), "content": output}, "exit": exit,
            "evidence": {name: canonical.digest(f"a {name}") for name in said["evidence"]},
            "used": {"seconds": 3, "cpu_ms": 900, "peak_memory": 4096},
        } | changes
        return entry["result"]

    def report_result(self, entry, **changes):
        said = self.call("result", entry["result"] | changes)[1]
        self.step(entry, "result reported")
        return said

    def ended(self, clean=True, **more):
        return {"what": "ended", "journal_closed": True, "nothing_remains": clean, "input_received": True} | more

    def never(self):
        return {"what": "never started", "journal_closed": True, "nothing_remains": True, "input_received": False}

    def close(self, entry, **more):
        """Close the attempt in the journal. After this it can never start here."""
        if not entry["closed"]:
            entry["closed"] = True
            self.write("closed", job=entry["job"], number=entry["number"])
        if entry["result"] or entry["state"] == "running":
            how = "ran"
        elif entry.get("unsure") or "start allowed" in entry["steps"]:
            how = "may have run"
        else:
            how = "did not run"
        received = "input received" in entry["steps"] or entry.get("unsure")
        entry["proof"] = self.ended(command=how, **more) if received else self.never()
        return entry["proof"]

    def report_end(self, entry, proof=None):
        proof = proof or self.close(entry)
        entry["closed"] = entry["closed"] or proof["journal_closed"]
        said = self.call("ended", {"attempt": {"job": entry["job"], "number": entry["number"]}, "proof": proof})[1]
        self.step(entry, "end reported")
        return said

    def give_back(self, entry, why="no worker copy fits", proof=None):
        proof = proof or self.close(entry)
        return self.call("return", {"permit": entry["permit"], "proof": proof, "why": why})

    def lose_journal(self):
        """The journal is lost. The machine says so, and a new journal begins.

        When an operator puts it back into service, the new journal goes on from the journal mark that
        the service has. Only this made-up machine does that. omniManager's test machine is replaced.
        """
        self.begin()
        said = self.send("journal", {"call": {"lost": True}})[1]
        self.known = self.tell("next", {}, self.marks[-1], None)[1].get("journal")
        return said

    def send_journal(self, lost=False):
        if lost:
            return self.lose_journal()
        keep = ("job", "number", "ring", "profile")
        entries = []
        for e in self.journal.values():
            entry = {k: e[k] for k in keep} | {"steps": e["steps"]}
            if e["choice"] and "choice accepted" in e["steps"]:
                entry |= {"worker": e["choice"]["worker"], "copy": e["choice"]["copy"]}
            if e.get("proof"):
                entry["proof"] = e["proof"]
            entries.append(entry)
        return self.call("journal", {"entries": entries})[1]

    # Everything together

    def take(self, job=None):
        """From the launch to an entry with a permit. None when there is no launch."""
        while not [x for x in self.launches if job in (None, x[0])]:
            if not self.next():
                return None
        wanted = next(x for x in self.launches if job in (None, x[0]))
        entry = self.fetch(*wanted)
        self.launches.remove(wanted)
        return entry

    def go_on(self, entry):
        """What this machine does next. It repeats what was not answered. True when the end is reported."""
        steps = entry["steps"]
        if entry["closed"] or entry["result"] and "result reported" in steps:
            self.report_end(entry, entry.get("proof"))
            return True
        if entry["state"] == "new":
            if self.redeem(entry).get("do") == "stop":
                self.close(entry)
        elif entry["state"] == "released":
            self.start(entry)
        elif entry["state"] == "running" and "start reported" not in steps:
            self.report_start(entry)
        elif entry["state"] == "running":
            self.work(entry)
        else:
            self.report_result(entry)
        return False

    def go(self, entry=None, rounds=6):
        """Redeem, start, work, report the result and prove the end."""
        entry = entry or self.take()
        if entry is None:
            return None
        for _ in range(rounds):
            said = self.redeem(entry)
            if said.get("do") != "ask again":
                break
            self.wait()
        if self.start(entry):
            self.report_start(entry)
            self.work(entry)
            self.report_result(entry)
            self.report_end(entry)
        return entry
