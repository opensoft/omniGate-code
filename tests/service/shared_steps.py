"""Take the shared ring examples apart, into the records that the service has."""

from copy import deepcopy

from omnigate.ring_rules import collect
from omnigate.rings.decisions import Engine
from omnigate.service import rules

OPERATIONS = ("reserve", "dispatch", "deliver", "accept_result", "terminate", "reclaim")
FORM = ("kind", "schema_version")


def bare(value, *more):
    return {k: v for k, v in value.items() if k not in (*FORM, *more)}


def record(origin):
    return {
        "job": origin["job"], "name": origin["attempt"], "ring": origin["ring"],
        "machine": origin["device"], "source": origin["source"], "tenant": origin["tenant"],
        "profile": origin["profile"], "data": origin["classification"], "expires": origin["expires"],
        "charge": origin["charge"], "overhead": origin["overhead"], "size": origin["size"],
        "destination": origin["destination"],
    }


def facts(state, event):
    """What the ring records, the enrollment service, the evidence and the machine would say."""
    scope, said = event["request"]["scope"], event["facts"]
    device = state["devices"][scope["device"]]
    online = device["online"] and said.get("online") is not False
    ends = device.get("test_expiry", {})
    never = "9999-12-31T23:59:59Z"
    memberships = {name: bare(m, "ring") for name, m in state["memberships"].items()}
    for member in memberships.values():
        member["affiliated"] = member["affiliated"] and said.get("affiliated", False)
    return {
        "machine": {
            "machine": device["id"], "owner": device["owner"], "person": device["person"],
            "verified": state["participant"]["verified"] and device["person"] == state["participant"]["person"],
            "route": device["route"], "tier": device["tier"], "revision": device["revision"],
            "work": device["work"], "consent": device["consent"] and bare(device["consent"], "installation"),
            "memberships": memberships,
            "controls": {name: bare(c) for name, c in device["controls"].items()},
            "plan": {
                "selected": {name: bare(x) for name, x in device["selected"].items()},
                **{k: device[k] for k in ("limit", "zone", "window", "idle_only", "battery_ok")},
            },
        },
        "lease": {
            "machine": device["lease"]["installation"],
            **{k: device["lease"][k] for k in ("profile", "rings", "expires")},
        },
        "evidence": {
            "state": device["state"], "runtime": said.get("runtime", 0),
            "qualified": {
                ring: {p: {"revision": n, "expires": ends.get(ring, {}).get(p, never)} for p, n in rows.items()}
                for ring, rows in device["qualified"].items()
            },
        },
        "health": {
            "online": online, "idle": said.get("idle", False), "battery": said.get("battery", True),
            "zone": said.get("zone", device["zone"]), "enforced": said.get("enforced", False),
            **{k: said.get(k, [1, 1, 1, 1]) for k in ("safe", "policy_limit", "quantum")},
        },
        "rings": {name: bare(ring, "id") for name, ring in state["rings"].items()},
    }


def holds(state, device):
    return [
        {
            "attempt": record(item["attempt"]),
            **{k: item[k] for k in ("revision", "charge", "status", "cancelled", "until")},
        }
        for item in state["reservations"].values()
        if item["device"] == device
    ]


def translated(state, event):
    """One shared request, asked again from the service's own records."""
    said, request = event["facts"], event["request"]
    held = state["reservations"].get(request["scope"]["attempt"])
    origin = said.get("origin") or held["attempt"]
    asked = rules.question(
        request["operation"], event["at"], record(origin), facts(state, event),
        {g["stage"]: {"passed": g["passed"], "expires": g["expires"]} for g in said.get("gates", [])},
        revoked=said.get("revoked", False), ended=said.get("terminated", False),
        clean=said.get("reclaimed", False),
    )
    # The service gives neither: it asks once for each step, and always as itself.
    asked["request"]["operation_id"] = request["operation_id"]
    asked["actor"] = event["actor"]
    return asked


def steps():
    """Every shared step of these operations, asked from translated records.

    A step that repeats an operation ID is asked together with the first one, because the
    ring rules read no earlier receipts. Each row has the name, whether that was needed, the
    decision and the expected one.
    """
    for sample, expected in collect():
        engine = Engine(sample["initial"])
        first = {}
        for number, (event, step) in enumerate(zip(sample["events"], expected["steps"]), 1):
            request = event["request"]
            state = deepcopy(engine.state)
            if request["operation"] in OPERATIONS:
                before = first.get(request["operation_id"])
                asked = translated(state, event)
                if before:
                    state, earlier = before
                    events = [translated(state, earlier), asked]
                else:
                    first[request["operation_id"]] = (state, event)
                    events = [asked]
                device = request["scope"]["device"]
                decision = rules.decide(event["at"], facts(state, event), holds(state, device), *events)
                wanted = step["decision"]
                yield (
                    f"{sample['case']}-{sample['variant']}-{number}", bool(before),
                    (decision.outcome, decision.reason), (wanted["outcome"], wanted["reason"]),
                )
            engine.apply(event)
