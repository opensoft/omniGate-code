"""Ask the ring rules about the service's own records.

The ring rules replay a whole situation and keep nothing between two calls. This module
writes one machine, its owner's rings and the capacity that is taken there in the form
that they read, and asks for one decision. It decides nothing itself.

The answer counts only while the caller's transaction keeps those records unchanged.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from .. import ring_rules

FORM = {"schema_version": "candidate.1"}
ACTORS = {
    "reserve": "scheduler",
    "deliver": "host",
    "terminate": "host",
    "reclaim": "host",
    "accept_result": "domain",
}
GRANTED = {
    "reserve": "reserved",
    "dispatch": "dispatched",
    "deliver": "delivered",
    "accept_result": "accepted",
    "terminate": "terminated",
    "reclaim": "reclaimed",
}


@dataclass(frozen=True)
class Decision:
    outcome: str
    reason: str

    @property
    def granted(self):
        return self.outcome == "allow"


def offset(zone, at):
    """The machine's own clock, in minutes from UTC, at one moment."""
    when = datetime.fromisoformat(at).astimezone(UTC)
    return int(when.astimezone(ZoneInfo(zone)).utcoffset().total_seconds() // 60)


def attempt(record):
    """One attempt as the ring rules see it.

    No worker is chosen when capacity is reserved. The machine's own name therefore stands
    in the worker field, here and in its lease, and the service checks the chosen worker
    itself.
    """
    return {
        "kind": "attempt",
        **FORM,
        "job": record["job"],
        "attempt": record["name"],
        "ring": record["ring"],
        "device": record["machine"],
        "source": record["source"],
        "tenant": record["tenant"],
        "worker": record["machine"],
        "profile": record["profile"],
        # A result names where it goes. Everything else goes to its own ring.
        "destination": record.get("destination", "result-" + record["ring"]),
        "classification": record["data"],
        "expires": record["expires"],
        "charge": record["charge"],
        "overhead": record["overhead"],
        "size": record["size"],
    }


def reservation(hold):
    return {
        "kind": "reservation",
        **FORM,
        "attempt": attempt(hold["attempt"]),
        "device": hold["attempt"]["machine"],
        "ring": hold["attempt"]["ring"],
        "revision": hold["revision"],
        "charge": hold["charge"],
        "status": hold["status"],
        "cancelled": hold["cancelled"],
        "until": hold["until"],
    }


def installation(machine, lease, evidence, health):
    plan = machine["plan"]
    consent = machine["consent"]
    name = machine["machine"]
    return {
        "kind": "installation",
        **FORM,
        "id": name,
        "owner": machine["owner"],
        "person": machine["person"],
        "route": machine["route"],
        "tier": machine["tier"],
        "state": evidence["state"],
        "revision": machine["revision"],
        "applied": machine["revision"],
        "selected": {
            ring: {"kind": "selection", **FORM, **selection}
            for ring, selection in plan["selected"].items()
        },
        "limit": plan["limit"],
        "zone": plan["zone"],
        "window": plan["window"],
        "idle_only": plan["idle_only"],
        "battery_ok": plan["battery_ok"],
        "consent": consent and {"kind": "consent", **FORM, "installation": name, **consent},
        "work": machine["work"],
        "lease": {
            "kind": "binding",
            **FORM,
            "installation": lease["machine"],
            "worker": lease["machine"],
            "profile": lease["profile"],
            "rings": lease["rings"],
            "expires": lease["expires"],
        },
        "qualified": {
            ring: {profile: row["revision"] for profile, row in profiles.items()}
            for ring, profiles in evidence["qualified"].items()
        },
        "controls": {
            ring: {"kind": "control", **FORM, **control}
            for ring, control in machine["controls"].items()
        },
        "pending": [],
        "online": health["online"],
    }


def situation(at, facts, holds):
    machine = facts["machine"]
    return {
        "clock": at,
        "offsets": [[at, offset(machine["plan"]["zone"], at)]],
        "participant": {
            "kind": "participant",
            **FORM,
            "person": machine["person"],
            "verified": machine["verified"],
            "subjects": [],
        },
        "devices": {
            machine["machine"]: installation(
                machine, facts["lease"], facts["evidence"], facts["health"]
            )
        },
        "rings": {
            name: {"kind": "ring", **FORM, "id": name, **ring}
            for name, ring in facts["rings"].items()
        },
        "memberships": {
            name: {"kind": "membership", **FORM, "ring": name, **membership}
            for name, membership in machine["memberships"].items()
        },
        "invites": {},
        "reservations": {hold["attempt"]["name"]: reservation(hold) for hold in holds},
    }


def deadline(facts, record, gates):
    """How long a reservation may last: until the first thing that it rests on ends."""
    machine = facts["machine"]
    if record["ring"] not in machine["memberships"] or not machine["consent"]:
        return "1970-01-01T00:00:00Z"  # it rests on nothing
    tested = facts["evidence"]["qualified"].get(record["ring"], {}).get(record["profile"])
    ends = [
        record["expires"],
        machine["memberships"][record["ring"]]["expires"],
        facts["lease"]["expires"],
        machine["consent"]["expires"],
        *(gate["expires"] for gate in gates.values()),
    ]
    return min(ends + ([tested["expires"]] if tested else []))


def question(operation, at, record, facts, gates, *, revoked=False, ended=False, clean=False, use=None):
    """One request to the ring rules about one attempt, with what the other parts said."""
    machine, health = facts["machine"], facts["health"]
    ring = facts["rings"].get(record["ring"], {})
    wanted = attempt(record)
    member = machine["memberships"].get(record["ring"], {})
    said = {
        "revoked": revoked,
        "affiliated": member.get("affiliated", False),
        "battery": health["battery"],
        "idle": health["idle"],
        "online": health["online"],
        "zone": health["zone"],
        "enforced": health["enforced"],
        "safe": health["safe"],
        "policy_limit": health["policy_limit"],
        "quantum": health["quantum"],
        "runtime": facts["evidence"]["runtime"],
        "origin": wanted,
        "gates": [
            {
                "kind": "gate",
                **FORM,
                "attempt": record["name"],
                "issuer": {"release": ring.get("source", "none"), "isolation": "host", "result": "domain"}[stage],
                "stage": stage,
                "passed": gate["passed"],
                "expires": gate["expires"],
            }
            for stage, gate in gates.items()
        ],
    }
    if operation in ("terminate", "reclaim"):
        said |= {"terminated": ended, "reclaimed": clean}
        said |= {k: v for k, v in (use or {}).items() if k in ("cpu_ms", "peak_memory")}
        payload = {}
    else:
        payload = {"attempt": wanted}
    return {
        "actor": ACTORS.get(operation) or ring.get("source", "none"),
        "at": at,
        "facts": said,
        "request": {
            "kind": "request",
            **FORM,
            "operation": operation,
            "operation_id": "ask",
            "expected_revision": machine["revision"],
            "scope": {
                "device": record["machine"],
                "ring": record["ring"],
                "profile": record["profile"],
                "attempt": record["name"],
            },
            "payload": payload,
        },
    }


def decide(at, facts, holds, *events):
    """The decision on the last of these requests."""
    report = ring_rules.run(
        {
            "kind": "input",
            **FORM,
            "case": "service",
            "variant": "ask",
            "initial": situation(at, facts, holds),
            "events": list(events),
        }
    )
    decision = report["steps"][-1]["decision"]
    return Decision(decision["outcome"], decision["reason"])


def ask(operation, at, record, facts, holds, gates, **said):
    """One decision of the ring rules about one attempt.

    `facts` holds what the other parts said about the machine, `holds` the capacity that is
    taken there and `gates` the proofs by stage, each with `passed` and `expires`.
    """
    tested = facts["evidence"]["qualified"].get(record["ring"], {}).get(record["profile"])
    if tested and tested["expires"] <= at:
        # The rules keep this date beside the machine, where an input has no place for it.
        return Decision("deny", "qualification_missing")
    try:
        decision = decide(at, facts, holds, question(operation, at, record, facts, gates, **said))
    except (ring_rules.Invalid, KeyError, TypeError, ValueError):
        # Another part said something that the rules do not know. That allows nothing.
        return Decision("deny", "malformed")
    if decision.granted and decision.reason != GRANTED[operation]:
        return Decision("deny", "unexpected_" + decision.reason)
    return decision
