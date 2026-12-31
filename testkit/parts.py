"""PROVISIONAL stand-ins for the parts that omniGate asks. They decide nothing cleverly.

Each keeps plain records that a test may change at any moment. All of them run in one local
HTTP server, and each signs its answers with its own identity of the test run.
"""

import time
from collections import Counter, defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import RLock, Thread

from omnigate.service import canonical, identity
from omnigate.service.ports.pull import GUARANTEES

from .issuer import Issuer
from .within import Plain


class No(Exception):
    """The part answers and refuses."""


class Part:
    role = None

    def __init__(self, issuer, name=None):
        self.name = name or f"test-{self.role}"
        self.identity = issuer.identity(self.role, self.name)
        self.lock = RLock()
        self.calls = Counter()
        self.seen = []
        self.faults = defaultdict(list)

    def fail(self, call, *how):
        """The next calls fail in this order: silent, refuse, lost, twice, stranger, or seconds to wait."""
        self.faults[call] += how

    def always(self, call, how):
        self.faults[call] = _Endless(how)

    def heal(self, call=None):
        if call:
            self.faults.pop(call, None)
        else:
            self.faults.clear()

    def identity_(self, body):
        return {"name": self.name}

    def handle(self, call, body):
        with self.lock:
            self.calls[call] += 1
            self.seen.append((call, body))
            return getattr(self, "identity_" if call == "identity" else call)(body)


class _Endless(list):
    def __init__(self, how):
        super().__init__([how])
        self.how = how

    def pop(self, *_):
        return self.how


class Approval(Part):
    role = "approval"

    def __init__(self, issuer):
        super().__init__(issuer)
        self.jobs = {}
        self.held = {}
        self.outcomes = {}

    def approval(self, body):
        return self.jobs.get(body["job"], {"approval": None})

    def claim(self, body):
        mine = self.held.setdefault(body["job"], body)
        return {"held": mine["claimant"] == body["claimant"]}

    def claims(self, body):
        return {"jobs": [{k: c[k] for k in ("job", "scope", "digest")} for c in self.held.values() if c["claimant"] == "omnigate"]}

    def record(self, body):
        self.outcomes.setdefault(body["job"], []).append(body["outcome"])
        return {"recorded": True}


class Factory(Part):
    role = "factory"

    def __init__(self, issuer):
        super().__init__(issuer)
        self.profiles = {}
        self.workers = {}
        self.out = {}       # by job and number: the open sign-outs
        self.ended = {}     # by job and number: how often the end was confirmed
        self.signed_in = Counter()
        self.reports = []

    def profile(self, body):
        found = self.profiles.get(body["profile"])
        if not found:
            raise No("no such profile")
        fits = body["skill"] in found["skills"] and body["command"] in found["commands"]
        return {"qualified": found["qualified"] and fits, "expires": found["expires"], "executors": found["executors"]}

    def worker(self, body):
        found = self.workers.get(body["worker"])
        if not found:
            raise No("no such worker")
        fits = body["command"] in found["commands"] and body["version"] == found["version"]
        return {"profile": found["profile"], "approved": found["approved"] and fits, "expires": found["expires"]}

    def sign_out(self, body):
        key = (body["job"], body["number"])
        if key in self.out:
            return {"state": "given"}
        if key in self.ended:
            return {"state": "refused", "reason": "the end was reported before"}
        if any((o["worker"], o["copy"]) == (body["worker"], body["copy"]) for o in self.out.values()):
            return {"state": "refused", "reason": "the worker copy is signed out elsewhere"}
        self.out[key] = {k: body[k] for k in ("job", "number", "machine", "worker", "copy")}
        return {"state": "given"}

    def confirm(self, body):
        return {"current": (body["job"], body["number"]) in self.out}

    def report_end(self, body):
        key = (body["job"], body["number"])
        self.reports.append(body)
        if self.out.pop(key, None):
            self.signed_in[key] += 1
        self.ended[key] = self.ended.get(key, 0) + 1
        return {"confirmed": True}

    def open(self, body):
        return {"signouts": list(self.out.values())}


class Enrollment(Part):
    role = "enrollment"

    def __init__(self, issuer):
        super().__init__(issuer)
        self.leases = {}
        self.bindings = {}
        self.keys = {}

    def lease(self, body):
        if body["machine"] not in self.leases:
            raise No("no such machine")
        return self.leases[body["machine"]]

    def binding(self, body):
        found = self.bindings.get((body["worker"], body["copy"]))
        if not found:
            raise No("no such worker copy")
        return found

    def genuine(self, body):
        proof = dict(body["proof"])
        signature = proof.pop("signature", "")
        key = self.keys.get(proof.get("host"))
        return {"genuine": bool(key) and identity.signed(key, proof, signature)}


class Evidence(Part):
    role = "evidence"

    def __init__(self, issuer):
        super().__init__(issuer)
        self.machines = {}

    def machine(self, body):
        if body["machine"] not in self.machines:
            raise No("no evidence for this machine")
        return self.machines[body["machine"]]


class Domain(Part):
    """Checks each result on its own: it knows what the made-up command has to give."""

    role = "domain"

    def __init__(self, issuer):
        super().__init__(issuer)
        self.expected = {}
        self.answer = None
        self.approve = None
        self.uses = []

    def check(self, body):
        if self.answer:
            return {"state": self.answer}
        right = self.expected.get(body["job"]) == body["result"]["output"]["digest"]
        return {"state": "confirmed" if right else "rejected"}

    def use(self, body):
        if self.approve is None:
            raise No("nobody has decided about the use yet")
        self.uses.append(body["job"])
        return {"approved": self.approve}


class Rings(Part):
    role = "rings"

    def __init__(self, issuer):
        super().__init__(issuer)
        self.machines = {}
        self.rings = {}
        self.unreleased = set()     # jobs whose data is not released
        self.until = None

    def machine(self, body):
        if body["machine"] not in self.machines:
            raise No("no such machine")
        return self.machines[body["machine"]]

    def ring(self, body):
        return {"ring": self.rings.get(body["ring"])}

    def release(self, body):
        return {"passed": body["job"] not in self.unreleased, "expires": self.until}


class Launcher(Part):
    """Delivers a launch request to a machine. It holds each attempt until it has ended."""

    role = "launcher"

    def __init__(self, issuer, name="test-push", version="1"):
        super().__init__(issuer, name)
        self.record = {"name": name, "version": version, "digest": canonical.digest(f"{name} {version}")}
        self.says = {"guarantees": list(GUARANTEES), "available": True}
        self.deliver = {}
        self.requests = []
        self.report = None
        self.times = 1

    def describe(self, body):
        return self.record | self.says

    def launch(self, body):
        self.requests.append(body)
        for _ in range(self.times):
            self.deliver[body["machine"]](body)
        return {"state": "delivered", "machine": body["machine"]}

    def observe(self, body):
        if self.report:
            return self.report
        sent = [r for r in self.requests if (r["job"], r["attempt"]) == (body["job"], body["attempt"])]
        return {"state": "delivered"} if sent else {}

    def cancel(self, body):
        return {"state": "asked"}

    def list_owned(self, body):
        return {"attempts": [[r["job"], r["attempt"]] for r in self.requests], "complete": True}


class Clock(Part):
    role = "clock"

    def __init__(self, issuer, clock):
        super().__init__(issuer)
        self.clock = clock

    def now(self, body):
        return {"now": self.clock.now()}


class Parts:
    """All stand-ins behind one address on the local machine, or behind one socket file."""

    def __init__(self, issuer, clock, file=None):
        self.issuer = issuer
        self.stranger = Issuer("another-run")
        self.approval, self.factory = Approval(issuer), Factory(issuer)
        self.enrollment, self.evidence = Enrollment(issuer), Evidence(issuer)
        self.domain, self.rings = Domain(issuer), Rings(issuer)
        self.launcher, self.clock = Launcher(issuer), Clock(issuer, clock)
        self.all = {p.role: p for p in vars(self).values() if isinstance(p, Part)}
        parts = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def do_POST(self):
                parts.serve(self)

            def log_message(self, *args):
                pass

        self.server = Plain(str(file), Handler) if file else ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def url(self, role):
        return f"http://127.0.0.1:{self.server.server_port}/{role}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def serve(self, http):
        _, role, call = http.path.split("/")
        part = self.all[role]
        body = canonical.read(http.rfile.read(int(http.headers["Content-Length"])))
        waiting = part.faults.get(call)
        fault = waiting.pop(0) if waiting else None
        if isinstance(fault, (int, float)):
            time.sleep(fault)
        if fault == "silent":
            return
        try:
            if fault == "refuse":
                raise No("too many questions, ask later")
            said, status = part.handle(call, body), 200
            if fault == "twice":
                said = part.handle(call, body)
        except No as no:
            said, status = {"reason": str(no)}, 400
        if fault == "lost":
            return
        raw = canonical.write(said)
        signer = self.stranger.identity(role, part.name) if fault == "stranger" else part.identity
        http.send_response(status)
        http.send_header("Content-Type", "application/json")
        http.send_header("Content-Length", str(len(raw)))
        http.send_header("Omnigate-Proof", signer.proof(http.headers["Omnigate-Nonce"], status, raw))
        http.end_headers()
        http.wfile.write(raw)
