"""One whole made-up factory around one service: parts, machines, people, clock, observer."""

import secrets
import shutil
import tempfile
from copy import deepcopy
from pathlib import Path

from omnigate.service import canonical
from omnigate.service.api import answer
from omnigate.service.app import Service
from omnigate.service.ports import pull
from omnigate.service.settings import load

from .clock import TestClock
from .issuer import Issuer
from .machine import Machine
from .observer import Observer
from .parts import Parts

MADE = []       # the folder of each world, so that a run can show that nothing remains
COUNTS = []     # what each observer saw
FAR = "2026-03-01T00:00:00Z"
COMMAND = canonical.digest("turn the input around")
SETUP = canonical.digest("the publisher's setup")


def executor(name="open-bot", version="1"):
    return {"name": name, "version": version, "digest": canonical.digest(f"{name} {version}")}


# One factory. A test may give another plan, and the settings folder holds two more.
PLAN = {
    "rings": {"alpha": {"source": "source-alpha", "tenant": "tenant-alpha", "mode": "private", "data": "released"}},
    "skill": "turn-text",
    "profiles": {"text-worker": ["turn-text"]},
    "executors": {"linux": [executor()]},
    "machines": {
        "m1": {"kind": "linux", "slots": 2, "rings": ["alpha"], "copies": [("writer", 1), ("writer", 2)]},
        "m2": {"kind": "linux", "slots": 2, "rings": ["alpha"], "copies": [("writer", 3), ("writer", 4)]},
    },
    "workers": {"writer": "text-worker"},
    "limits": {},
}


class World:
    def __init__(self, server, plan=None, start=True, **plans):
        self.server = server
        self.plan = deepcopy(PLAN) | deepcopy(plan or {}) | plans
        self.clock, self.issuer, self.observer = TestClock(), Issuer(), Observer()
        self.parts = Parts(self.issuer, self.clock)
        self.database = server.create()
        shm = Path("/dev/shm")
        self.folder = Path(tempfile.mkdtemp(prefix="omnigate-state-", dir=shm if shm.is_dir() else None))
        MADE.append(self.folder)
        self.requests, self.service = {}, None
        self.people = {
            "caller": self.issuer.identity("caller", "app-1", kind="client", scope="team-1"),
            "stranger": self.issuer.identity("caller", "app-2", kind="client", scope="team-2"),
            "operator": self.issuer.identity("operator", "olga", kind="person"),
        }
        self.deciders = {}
        self.machines = {name: self.machine(name, row) for name, row in self.plan["machines"].items()}
        self.fill()
        self.settings = self.make()
        if start:
            self.start()
            self.health()

    def close(self):
        if self.service:
            self.service.close()
        self.parts.close()
        self.server.drop(self.database)
        shutil.rmtree(self.folder, ignore_errors=True)
        COUNTS.append(self.observer.counts())

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    # The made-up factory

    def machine(self, name, row):
        worker_profile = self.plan["workers"]
        copies = [
            {"worker": w, "version": "1", "copy": c, "profile": worker_profile[w]} for w, c in row["copies"]
        ]
        made = Machine(self, name, row["kind"], copies, self.plan["executors"][row["kind"]][0])
        self.parts.launcher.deliver[name] = made.receive
        return made

    def fill(self):
        """The records of each part, all of them fitting. A test then breaks one of them."""
        parts, plan = self.parts, self.plan
        profiles = list(plan["profiles"])
        parts.rings.until = FAR
        for name, ring in plan["rings"].items():
            parts.rings.rings[name] = {
                "name": name, "data": ring["data"], "instance": ring["tenant"], "label": name, "mode": ring["mode"],
                "source": ring["source"], "steward": "steward", "terms": 1, "tier": "volunteer", "work_class": "compute",
            }
        for name, profile in plan["profiles"].items():
            every = [e for rows in plan["executors"].values() for e in rows]
            parts.factory.profiles[name] = {
                "skills": profile, "commands": [COMMAND], "qualified": True, "expires": FAR, "executors": list(every),
            }
        for worker, profile in plan["workers"].items():
            parts.factory.workers[worker] = {
                "profile": profile, "version": "1", "commands": [COMMAND], "approved": True, "expires": FAR,
            }
        for name, row in plan["machines"].items():
            machine, rings = self.machines[name], row["rings"]
            slots = row["slots"]
            parts.enrollment.keys[name] = bytes.fromhex(machine.identity.who["key"])
            parts.enrollment.leases[name] = {
                "lease": f"lease-{name}-1", "machine": name, "current": True, "profile": "successor", "rings": rings, "expires": FAR,
            }
            for copy in machine.copies:
                parts.enrollment.bindings[copy["worker"], copy["copy"]] = {"machine": name, "revision": 1, "current": True}
            parts.evidence.machines[name] = {
                "machine": name, "setup": {"signed": True, "digest": SETUP, "executors": list(plan["executors"][row["kind"]])},
                "escape": {
                    "level": 1, "passed": True, "tested": self.clock.now(), "setup": SETUP,
                    "networks": ["none", "approved"], "executors": list(plan["executors"][row["kind"]]),
                },
                "qualified": {ring: {p: {"revision": 1, "expires": FAR} for p in profiles} for ring in rings},
                "runtime": 1, "state": "ready", "update_waits_since": None,
            }
            window = [0, 1440]
            parts.rings.machines[name] = {
                "machine": name, "owner": row.get("owner", "owner"), "person": row.get("owner", "owner"), "verified": True,
                "route": "personal", "tier": "managed", "revision": 1, "work": True,
                "consent": {
                    "config": "test", "owner": row.get("owner", "owner"), "purpose": "install", "release": "v1", "reporting": "usage",
                    "start": self.clock.now(), "expires": FAR,
                },
                "memberships": {
                    ring: {"affiliated": True, "expires": FAR, "generation": 1, "person": row.get("owner", "owner"), "status": "active", "terms": 1}
                    for ring in rings
                },
                "controls": {},
                "plan": {
                    "selected": {
                        ring: {"generation": 1, "profiles": profiles, "share": 10000 // len(rings), "slots": slots, "terms": 1, "window": window}
                        for ring in rings
                    },
                    "limit": [8000, 2**34, 2**36, slots], "zone": "Etc/UTC", "window": window, "idle_only": True, "battery_ok": False,
                },
            }

    def make(self, **changes):
        """The settings as an operator would write them."""
        parts = {role: {"url": self.parts.url(role), "name": p.name} for role, p in self.parts.all.items() if role not in ("launcher", "clock")}
        launcher = {"name": pull.Pull.name, "version": pull.Pull.version, "digest": pull.digest()}
        if self.plan.get("push"):
            launcher = self.parts.launcher.record | {"url": self.parts.url("launcher")}
        return {
            "version": "provisional.omnigate.settings.1", "mode": "standalone-test", "run": self.issuer.run,
            "issuer": self.issuer.public, "state": str(self.folder / "state"), "database": self.server.dsn(self.database),
            "listen": {"host": "127.0.0.1", "port": 0}, "parts": parts,
            "launchers": {kind: launcher for kind in self.plan["executors"]}, "executors": self.plan["executors"],
            "machines": [{"machine": n, "kind": r["kind"]} for n, r in self.plan["machines"].items()],
            "profiles": [{"profile": n, "skills": s} for n, s in self.plan["profiles"].items()],
            "owner": "foundry-owner", "policy": "policy-1",
            "charge": {"work": [500, 2**20, 2**20, 1], "overhead": [50, 2**10, 0, 0]},
            "limits": self.plan["limits"], "pass_milliseconds": 50,
        } | changes

    # The service

    def start(self, **changes):
        self.service = Service(load(self.settings | changes), clock=self.clock)
        return self.service

    def restart(self, **changes):
        """Stop it without any goodbye, and start it again from its records alone."""
        if self.service:
            self.service.close()
        return self.start(**changes)

    def work(self, passes=1):
        for _ in range(passes):
            self.service.work()

    def wait(self, seconds=0, days=0, passes=1):
        self.clock.pass_(seconds, days)
        self.work(passes)

    def health(self):
        return {name: machine.health() for name, machine in self.machines.items()}

    def ask(self, way, operation, body=None, who=None):
        token = who.token if who else self.people[way].token
        return answer(self.service, way, operation, token, canonical.write(body or {}))

    def host(self, machine, operation, body):
        return answer(self.service, "host", operation, machine.identity.token, canonical.write(body))

    def operator(self, operation, **body):
        return self.ask("operator", operation, body)

    def decide(self, operation, name="anna", kind="person", **body):
        key = (name, kind)
        if key not in self.deciders:
            self.deciders[key] = self.issuer.identity("decision", name, kind=kind)
        return self.ask("decision", operation, body, self.deciders[key])

    # Jobs

    def request(self, job=None, operation=None, ring=None, text="abc", facts=None, **record):
        job = job or "job-" + secrets.token_hex(4)
        ring = ring or next(iter(self.plan["rings"]))
        row = self.plan["rings"].get(ring) or next(iter(self.plan["rings"].values()))
        made = {
            "version": "provisional.omnigate.request.1", "operation": operation or "op-" + secrets.token_hex(4),
            "envelope": {
                "schema_version": 1, "kind": "openxfactory-hermes-runtime-job-envelope-v2", "job_id": job,
                "job_type": "fixed-command", "issuer_principal_ref": {"principal_id": "app-1"},
            },
            "inputs": {"text": text},
            "record": {
                "version": "provisional.omnigate.job-record.1", "ring": ring, "class": "standard", "skill": self.plan["skill"],
                "command": COMMAND, "order": {"command": COMMAND, "actions": ["read-input"], "addresses": [], "scope": "text"},
                "inputs": {"text": canonical.digest(text)}, "evidence": ["log"], "source": row["source"], "work": "compute",
                "tenant": row["tenant"],
                "facts": {"rights": "user", "code": "own", "data": "released", "network": "none", "credentials": "none"}
                if facts is None else facts,
            } | record,
        }
        self.parts.domain.expected[job] = canonical.digest(text[::-1])
        self.requests[job] = made
        return made

    def approve(self, made, by=(("anna", "person"),), requester=("app-1", "client"), deputies=(), **changes):
        job = made["envelope"]["job_id"]
        covered = canonical.digest({"envelope": made["envelope"], "record": made["record"]})
        self.parts.approval.jobs[job] = {
            "approval": "approval-" + secrets.token_hex(4), "current": True, "digest": covered,
            "by": [{"name": n, "kind": k} for n, k in by], "requester": {"name": requester[0], "kind": requester[1]},
            "deputies": [{"name": n, "for": f} for n, f in deputies], "expires": FAR,
        } | changes
        return self.parts.approval.jobs[job]

    def submit(self, made=None, who=None, approve=True, **more):
        made = made or self.request(**more)
        if approve and made["envelope"]["job_id"] not in self.parts.approval.jobs:
            self.approve(made)
        return self.ask("caller", "submit", made, who and self.people[who])

    def job(self, **more):
        """Submit one normal job and place it. Returns its ID."""
        made = self.request(**more)
        status, said = self.submit(made)
        assert status == 200, said
        self.work()
        return made["envelope"]["job_id"]

    def source(self, job):
        return self.requests[job]["record"]["source"]

    def status(self, job, who=None):
        return self.ask("caller", "status", {"job": job}, who and self.people[who])[1]

    def stop(self, job, who=None):
        return self.ask("caller", "stop", {"job": job}, who and self.people[who])

    # Looking at the records, for tests only

    def rows(self, query, *args):
        with self.service.store.read() as rows:
            return rows.all(query, *args)

    def attempts(self, job):
        return self.rows("SELECT * FROM attempts WHERE job = %s ORDER BY number", job)

    def events(self, kind, job=None):
        return [e for e in self.rows("SELECT * FROM events WHERE kind = %s ORDER BY id", kind) if job in (None, e["job"])]

    def places(self):
        return self.rows("SELECT * FROM reservations WHERE released IS NULL ORDER BY id")

    def holder(self, job, number=None):
        """The machine that has the open attempt of a job."""
        found = [a["machine"] for a in self.attempts(job) if a["state"] != "closed"]
        assert found, f"{job} has no open attempt: {self.status(job)}"
        return self.machines[found[0]]

    # Restores

    def backup(self):
        return self.server.copy(self.database)

    def restore(self, saved, start=True):
        """Put an earlier copy of the database in place, with the service stopped."""
        self.service.close()
        self.server.restore(self.database, saved)
        if start:
            self.start()
