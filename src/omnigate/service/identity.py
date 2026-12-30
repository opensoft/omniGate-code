"""Who belongs to this test run, and what the service itself has signed.

The test kit issues every identity with a key that exists for one run. The settings hold
only the public half of it, so the service can check an identity and make none.
"""

from base64 import urlsafe_b64decode, urlsafe_b64encode

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from . import canonical

ROLES = (
    "caller", "host", "operator", "decision", "approval", "factory", "enrollment",
    "evidence", "domain", "rings", "launcher", "clock",
)


class Stranger(Exception):
    """No proof, a broken proof, or a proof from another test run or for another role."""


def text(raw):
    return urlsafe_b64encode(raw).decode().rstrip("=")


def raw(value):
    try:
        return urlsafe_b64decode(value.encode() + b"=" * (-len(value) % 4))
    except (ValueError, AttributeError, UnicodeError) as fault:
        raise Stranger("not a proof") from fault


def sign(key, item):
    return text(key.sign(canonical.write(item)))


def signed(public, item, signature):
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(raw(signature), canonical.write(item))
    except (InvalidSignature, ValueError, TypeError, Stranger):
        return False
    return True


class Checker:
    def __init__(self, run, issuer):
        self.run = run
        self.issuer = bytes.fromhex(issuer)

    def token(self, value, role, name=None):
        """The identity that a token proves, for this run and this role."""
        head, dot, signature = (value or "").partition(".")
        if not dot:
            raise Stranger("no proof of an identity")
        try:
            who = canonical.read(raw(head))
        except canonical.Malformed as fault:
            raise Stranger("not a proof") from fault
        if not isinstance(who, dict) or not signed(self.issuer, who, signature):
            raise Stranger("a proof that this test run did not issue")
        if who.get("run") != self.run:
            raise Stranger("a proof from another test run")
        if who.get("role") != role or (name is not None and who.get("name") != name):
            raise Stranger("a proof for somebody else")
        return who

    def answer(self, header, role, name, nonce, status, body):
        """An answer counts only when the part signed this answer to this question."""
        token, space, signature = (header or "").partition(" ")
        who = self.token(token, role, name)
        said = {"nonce": nonce, "status": status, "digest": canonical.digest(body)}
        if not space or not signed(bytes.fromhex(who["key"]), said, signature):
            raise Stranger("an answer that its part did not sign")
        return who
