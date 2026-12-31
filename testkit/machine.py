"""PROVISIONAL. A made-up machine with its own journal, worker copies and one fixed command.

It behaves as the source rules ask of the machine side. A test calls its steps one by one,
or lets it go through a whole job. Nothing real runs: a start is one count of the observer.
"""

import secrets

from omnigate.service import canonical
from omnigate.service.identity import sign


class Lost(Exception):
    """The answer of the service did not arrive. A test may let `answer` arrive later."""

    def __init__(self, operation, *answer):
        super().__init__(operation)
        self.answer = answer


class Machine:
    def __init__(self, world, name, kind, copies, executor):
        self.world, self.name, self.kind = world, name, kind
        self.identity = world.issuer.identity("host", name)
        self.copies = copies        # each with worker, version, copy, profile
        self.executor = executor
        self.report = {
            "online": True, "idle": True, "battery": False, "zone": "Etc/UTC", "enforced": True,
            "safe": [8000, 2**34, 2**36, 8], "policy_limit": [8000, 2**34, 2**36, 8], "quantum": [1, 1, 1, 1],
        }
        self.journal = {}           # by job and number: what this machine did
        self.launches = []
        self.lose = []              # the answers to these operations are lost, in this order
        self.refused = []

    # What the machine keeps

    def entry(self, job, number, ring="", profile=""):
        return self.journal.setdefault((job, number), {
            "job": job, "number": number, "ring": ring, "profile": profile, "steps": [], "nonce": None,
            "choice": None, "permit": None, "state": "new", "closed": False, "result": None,
        })

    def step(self, entry, name):
        if name not in entry["steps"]:
            entry["steps"].append(name)

    # Talking to the service

    def call(self, operation, body, lose=False):
        status, said = self.world.host(self, operation, body)
        self.world.observer.answer(operation, body, status, said)
        if lose or (self.lose and self.lose[0] == operation and self.lose.pop(0)):
            raise Lost(operation, status, said)
        if status != 200:
            self.refused.append((operation, said))
        return status, said

    def health(self, **changes):
        report = self.report | changes | {"at": self.world.clock.now(), "copies": self.copies}
        attempts = [
            {"job": e["job"], "number": e["number"], "running": e["state"] == "running"}
            for e in self.journal.values() if e["state"] in ("released", "running")
        ]
        return self.call("health", {"report": report, "attempts": attempts})[1]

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
        entry = self.entry(job, number, body["ring"], body["profile"])
        entry["permit"] = said["permit"]
        return entry

    def proof(self, shown, value, **changes):
        shown = {
            "host": self.name, "lease": self.world.parts.enrollment.leases[self.name]["lease"],
            "permit": shown["body"]["permit"], "nonce": value, "at": self.world.clock.now(),
        } | changes
        return shown | {"signature": sign(self.identity.key, shown)}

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
        binding = self.world.parts.enrollment.bindings[c["worker"], c["copy"]]["revision"]
        return {
            "worker": c["worker"], "version": c["version"], "copy": c["copy"], "binding": binding,
            "executor": dict(executor or self.executor),
        } | changes

    def redeem(self, entry, choice=None, nonce=None, proof=None, lose=False):
        """Show the permit with a choice. A repeat uses the same one-time value again."""
        entry["choice"] = choice or entry["choice"] or self.choose(entry)
        entry["nonce"] = nonce or entry["nonce"] or "n-" + secrets.token_hex(8)
        shown = self.proof(entry["permit"], entry["nonce"]) if proof is None else proof
        return self.redeemed(entry, *self.call(
            "redeem", {"permit": entry["permit"], "proof": shown, "nonce": entry["nonce"], "choice": entry["choice"]}, lose
        ))

    def redeemed(self, entry, status, said):
        """The answer to a redemption is here, at once or late."""
        if said.get("do") == "choose again":
            entry["nonce"], entry["refused"] = None, entry["choice"]
            entry["choice"] = None
        if status == 200 and said["do"] in ("ask again", "start"):
            self.step(entry, "choice accepted")
        if status == 200 and said["do"] == "start" and not entry["closed"] and entry["state"] == "new":
            self.step(entry, "input received")
            entry["state"], entry["input"] = "released", said
        return said

    # The work

    def start(self, entry):
        """Begin the work once. A closed entry of the journal never starts."""
        if entry["state"] != "released" or entry["closed"]:
            return False
        record = entry["input"]
        if {k: canonical.digest(v) for k, v in record["inputs"].items()} != entry["permit"]["body"]["inputs"]:
            self.close(entry)
            return False
        entry["state"] = "running"
        choice = entry["choice"]
        self.world.observer.start(entry["job"], entry["number"], self.name, choice["worker"], choice["copy"])
        return True

    def report_start(self, entry):
        self.call("started", {"job": entry["job"], "number": entry["number"]})
        self.step(entry, "start reported")

    def work(self, entry, exit=0, **changes):
        """The made-up command turns its input around. Returns the result to report."""
        said, body = entry["input"], entry["permit"]["body"]
        output = "".join(said["inputs"].values())[::-1] if exit == 0 else "failed"
        entry["state"] = "ended"
        self.world.observer.end(entry["job"], entry["number"])
        entry["result"] = {
            "attempt": {"job": entry["job"], "number": entry["number"]}, "choice": entry["choice"],
            "source": self.world.source(entry["job"]), "ring": body["ring"], "profile": body["profile"],
            "actions": said["order"]["actions"], "addresses": said["order"]["addresses"], "scope": said["order"]["scope"],
            "command": said["command"], "inputs": body["inputs"],
            "output": {"digest": canonical.digest(output), "content": output}, "exit": exit,
            "evidence": {"log": canonical.digest("a log")}, "used": {"seconds": 3, "cpu_ms": 900, "peak_memory": 4096},
        } | changes
        return entry["result"]

    def report_result(self, entry, **changes):
        said = self.call("result", entry["result"] | changes)[1]
        self.step(entry, "result reported")
        return said

    def ended(self, clean=True):
        return {"what": "ended", "journal_closed": True, "nothing_remains": clean, "input_received": True}

    def never(self):
        return {"what": "never started", "journal_closed": True, "nothing_remains": True, "input_received": False}

    def close(self, entry):
        """Close the attempt in the journal. After this it can never start here."""
        entry["closed"] = True
        entry["proof"] = self.never() if "input received" not in entry["steps"] else self.ended()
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

    def send_journal(self, lost=False):
        if lost:
            self.journal.clear()
            return self.call("journal", {"lost": True})[1]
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

    def go(self, entry=None, rounds=6):
        """Redeem, start, work, report the result and prove the end."""
        entry = entry or self.take()
        if entry is None:
            return None
        for _ in range(rounds):
            said = self.redeem(entry)
            if said.get("do") != "ask again":
                break
            self.world.work()
        if self.start(entry):
            self.report_start(entry)
            self.work(entry)
            self.report_result(entry)
            self.report_end(entry)
        return entry
