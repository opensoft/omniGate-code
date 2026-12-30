"""One small interface for each part that omniGate asks.

A stand-in and the real part answer the same calls, so settings alone exchange them. No
answer is used unless the part proves that it belongs to this test run and signed it.
"""

import secrets
from http.client import HTTPConnection, HTTPException
from urllib.parse import urlsplit

from .. import canonical
from ..identity import Stranger


class Silent(Exception):
    """No answer that can be used. Whether the part received the call is not known."""


class Refused(Exception):
    """The part answered and said no."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Part:
    """Calls one part. `needs` names what an answer must hold to be an answer at all."""

    role = None

    def __init__(self, setting, checker, seconds):
        url = urlsplit(setting["url"])
        self.host, self.port, self.path = url.hostname, url.port or 80, url.path.rstrip("/")
        self.name = setting["name"]
        self.checker = checker
        self.seconds = seconds

    def ask(self, call, body=None, needs=()):
        raw = canonical.write(body or {})
        nonce = secrets.token_hex(16)
        conn = HTTPConnection(self.host, self.port, timeout=self.seconds)
        try:
            conn.request(
                "POST", f"{self.path}/{call}", raw,
                {"Content-Type": "application/json", "Omnigate-Nonce": nonce, "Omnigate-Run": self.checker.run},
            )
            answer = conn.getresponse()
            status, said, header = answer.status, answer.read(), answer.getheader("Omnigate-Proof")
        except (OSError, HTTPException) as fault:
            raise Silent(f"{self.role} did not answer {call}") from fault
        finally:
            conn.close()
        self.checker.answer(header, self.role, self.name, nonce, status, said)
        try:
            found = canonical.read(said)
        except canonical.Malformed as fault:
            raise Silent(f"{self.role} gave no usable answer to {call}") from fault
        if status == 200 and isinstance(found, dict) and all(name in found for name in needs):
            return found
        if 400 <= status < 500 and isinstance(found, dict):
            raise Refused(str(found.get("reason", "refused")))
        raise Silent(f"{self.role} gave no usable answer to {call}")

    def identity(self):
        """Asked at the start. Raises Silent or Stranger."""
        self.ask("identity")


class Approval(Part):
    role = "approval"

    def approval(self, job):
        """The approval, the digest it covers, who gave it, who asked and who may stand in."""
        return self.ask("approval", {"job": job}, ("approval", "current", "digest", "by", "requester", "deputies", "expires"))

    def claims(self):
        """Every job on which this service holds the claim, with the scope and digest of it."""
        return self.ask("claims", needs=("jobs",))["jobs"]


class Factory(Part):
    role = "factory"

    def profile(self, profile, skill, command):
        """Whether the profile is qualified for this command, until when and with which executors."""
        return self.ask("profile", {"profile": profile, "skill": skill, "command": command}, ("qualified", "expires", "executors"))

    def worker(self, worker, version, skill, command):
        return self.ask("worker", {"worker": worker, "version": version, "skill": skill, "command": command}, ("profile", "approved", "expires"))

    def confirm(self, job, number):
        """Whether the sign-out for this attempt still stands."""
        return self.ask("confirm", {"job": job, "number": number}, ("current",))["current"] is True

    def open(self):
        return self.ask("open", needs=("signouts",))["signouts"]


class Enrollment(Part):
    role = "enrollment"

    def lease(self, machine):
        return self.ask("lease", {"machine": machine}, ("lease", "machine", "current", "profile", "rings", "expires"))

    def binding(self, worker, copy):
        return self.ask("binding", {"worker": worker, "copy": copy}, ("machine", "revision", "current"))

    def genuine(self, proof):
        return self.ask("genuine", {"proof": proof}, ("genuine",))["genuine"] is True


class Evidence(Part):
    role = "evidence"

    def machine(self, machine):
        return self.ask("machine", {"machine": machine}, ("machine", "setup", "escape", "qualified", "runtime", "state", "update_waits_since"))


class Domain(Part):
    role = "domain"


class Rings(Part):
    role = "rings"

    def machine(self, machine):
        return self.ask("machine", {"machine": machine}, ("machine", "owner", "person", "plan", "consent", "work", "memberships", "controls", "revision"))

    def ring(self, ring):
        """None when no such ring is known."""
        return self.ask("ring", {"ring": ring}, ("ring",))["ring"]

    def release(self, job, digest, data, source, ring):
        return self.ask("release", {"job": job, "digest": digest, "data": data, "source": source, "ring": ring}, ("passed", "expires"))


class Launcher(Part):
    role = "launcher"

    def describe(self):
        return self.ask("describe", needs=("name", "version", "digest", "guarantees", "available"))

    def launch(self, request):
        return self.ask("launch", request)

    def observe(self, attempt):
        return self.ask("observe", attempt)

    def cancel(self, attempt):
        return self.ask("cancel", attempt)

    def list_owned(self):
        return self.ask("list_owned", needs=("attempts", "complete"))


class Clock(Part):
    role = "clock"

    def now(self):
        return self.ask("now", needs=("now",))["now"]


# A call that must arrive is stored first and repeated until one of these stands in the answer.
CONFIRMS = {
    ("approval", "claim"): ("held",),
    ("approval", "record"): ("recorded",),
    ("factory", "sign_out"): ("state",),
    ("factory", "report_end"): ("confirmed",),
    ("domain", "check"): ("state",),
    ("domain", "use"): ("approved",),
}

__all__ = [
    "CONFIRMS", "Approval", "Clock", "Domain", "Enrollment", "Evidence", "Factory",
    "Launcher", "Part", "Refused", "Rings", "Silent", "Stranger",
]
