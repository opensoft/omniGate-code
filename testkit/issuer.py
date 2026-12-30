"""The identities of one test run. They are worth nothing outside it."""

import secrets

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from omnigate.service import canonical
from omnigate.service.identity import sign, text


class Identity:
    """A token that proves who this is, and a key to sign answers with."""

    def __init__(self, issuer, run, role, name, **more):
        self.role, self.name = role, name
        self.key = Ed25519PrivateKey.generate()
        self.who = {"run": run, "role": role, "name": name, "key": self.key.public_key().public_bytes_raw().hex(), **more}
        self.token = text(canonical.write(self.who)) + "." + sign(issuer, self.who)

    def proof(self, nonce, status, body):
        said = {"nonce": nonce, "status": status, "digest": canonical.digest(body)}
        return f"{self.token} {sign(self.key, said)}"


class Issuer:
    def __init__(self, run=None):
        self.run = run or "run-" + secrets.token_hex(6)
        self.key = Ed25519PrivateKey.generate()
        self.public = self.key.public_key().public_bytes_raw().hex()

    def identity(self, role, name, **more):
        return Identity(self.key, self.run, role, name, **more)
