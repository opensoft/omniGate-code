"""The launcher that needs no program of its own: the machine asks for its next launch.

Its record in the settings names this file by its digest, as for every other launcher.
"""

from pathlib import Path

from .. import canonical

# What every launcher has to promise, as the source rules list it.
GUARANTEES = (
    "a repeated delivery never causes a second start",
    "declined means that nothing was delivered",
    "a cancel is only a request",
    "it lists every attempt that it holds",
)


class Pull:
    name, version = "host-pull", "1"

    def describe(self):
        return {
            "name": self.name, "version": self.version, "digest": digest(),
            "guarantees": list(GUARANTEES), "available": True,
        }

    def launch(self, request):
        return {"state": "waits for the machine"}

    def observe(self, attempt):
        return None


def digest():
    return canonical.digest(Path(__file__).read_bytes())
