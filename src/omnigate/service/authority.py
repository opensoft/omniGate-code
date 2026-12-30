"""What the other parts say about a job on a machine, and whether it still allows the work.

`Facts` is asked for outside a change, because another part may be slow. The change then
reads the service's own records again and decides on both.
"""

from dataclasses import dataclass, field

from . import canonical, isolation, moments, rules
from .ports import Refused, Silent, Stranger

DAY = 86400
# What a clear "no" about a chosen worker copy means.
NO_BINDING = {"machine": None, "revision": None, "current": False}
NO_WORKER = {"profile": None, "approved": False, "expires": "1970-01-01T00:00:00Z"}


@dataclass
class Facts:
    """The answers of the other parts. A part that gave none is named in `silent`."""

    approval: dict | None = None
    machine: dict | None = None
    ring: dict | None = None
    lease: dict | None = None
    evidence: dict | None = None
    profile: dict | None = None
    release: dict | None = None
    binding: dict | None = None
    worker: dict | None = None
    silent: list = field(default_factory=list)

    def ask(self, name, call, *args, no=None):
        """`no` is what a clear refusal means. Without it, a refusal is as good as no answer."""
        try:
            setattr(self, name, call(*args))
        except (Silent, Stranger, Refused) as fault:
            if no and isinstance(fault, Refused):
                setattr(self, name, dict(no))
            else:
                self.silent.append(f"{name}: {fault}")


def gather(svc, job, machine, ring, profile, choice=None):
    """Everything that current authority and the evidence of one machine rest on."""
    record = job["request"]["record"] if job["request"] else {}
    facts = Facts()
    facts.ask("approval", svc.approval.approval, job["job"])
    facts.ask("machine", svc.rings.machine, machine)
    facts.ask("ring", svc.rings.ring, ring)
    facts.ask("lease", svc.enrollment.lease, machine)
    facts.ask("evidence", svc.evidence.machine, machine)
    if record:
        facts.ask("profile", svc.factory.profile, profile, record["skill"], record["command"])
        facts.ask("release", svc.rings.release, job["job"], job["digest"], record["facts"].get("data"), record["source"], ring)
    if choice:
        facts.ask("binding", svc.enrollment.binding, choice["worker"], choice["copy"], no=NO_BINDING)
        if record:
            facts.ask("worker", svc.factory.worker, choice["worker"], choice["version"], record["skill"], record["command"], no=NO_WORKER)
    return facts


def approved(at, job, approval, *askers):
    """Why the approval does not cover this job now. `askers` asked for it too."""
    if not approval["current"] or approval["expires"] <= at:
        return ["the approval is not current"]
    if approval["digest"] != job["digest"]:
        return ["the approval covers another digest"]
    if job.get("request"):
        askers = (*askers, job["request"]["envelope"]["issuer_principal_ref"]["principal_id"])
    if own_approval(approval, *askers):
        return ["an agent approved its own request"]
    return []


def own_approval(approval, *askers):
    """An agent or automated client may not approve what it asked for itself."""
    asked = {approval["requester"]["name"], *askers}
    return any(by["kind"] != "person" and by["name"] in asked for by in approval["by"])


def permitted(record, ring, data):
    """Why the ring does not permit the source, the kind of work or the data of a job."""
    wrong = []
    if record["source"] != ring["source"]:
        wrong.append("the ring does not permit this source")
    if record["work"] != ring["work_class"]:
        wrong.append("the ring does not permit this kind of work")
    if (data == "private" and ring["mode"] != "private") or (data == "released" and ring["data"] == "public"):
        wrong.append("the data of this job is not released for the ring")
    return wrong


def leased(at, machine, lease):
    if lease["machine"] != machine:
        return ["the lease names another machine"]
    if not lease["current"] or lease["expires"] <= at:
        return ["the lease is not current"]
    return []


def bound(machine, choice, binding):
    """The newest binding places this worker copy on this machine."""
    if binding["machine"] != machine or not binding["current"]:
        return ["the worker copy is not bound to this machine"]
    if binding["revision"] != choice["binding"]:
        return ["the choice names an older binding"]
    return []


def program(item):
    return (item["name"], item["version"], item["digest"])


def covered(svc, kind, facts):
    """The listed executors that the setup, the escape test and the profile all cover."""
    listed = {program(row) for row in svc.settings.executors[kind]}
    tested = {program(row) for row in facts.evidence["escape"].get("executors", [])}
    ready = {program(row) for row in facts.evidence["setup"]["executors"]}
    fitting = {program(row) for row in facts.profile["executors"]}
    return listed & tested & ready & fitting


def qualified(at, facts):
    if facts.profile["qualified"] and facts.profile["expires"] > at:
        return []
    return ["the profile is not qualified for this command"]


def proven(svc, at, machine, job, facts):
    """Why the evidence of this machine does not allow level 1 for this job."""
    evidence, escape = facts.evidence, facts.evidence["escape"]
    limits, wrong = svc.settings.limits, []
    if evidence["machine"] != machine:
        return ["the evidence names another machine"]
    if not evidence["setup"].get("signed"):
        wrong.append("the setup is not from the publisher's signed release")
    if escape.get("level") != 1 or not escape.get("passed"):
        wrong.append("no passed escape test for level 1")
    else:
        old = moments.age(escape["tested"], at)
        if old > limits["evidence_days"] * DAY:
            wrong.append("the escape test is too old")
        if old < 0:
            wrong.append("the escape test is dated in the future")
        if escape["setup"] != evidence["setup"].get("digest"):
            wrong.append("the escape test covers another setup")
        if not isolation.networks(job["request"]["record"]["facts"]) <= set(escape["networks"]):
            wrong.append("the escape test does not cover the network that the job needs")
    waits = evidence["update_waits_since"]
    if waits and moments.age(waits, at) >= limits["update_days"] * DAY:
        wrong.append("a security update has waited too long")
    wrong += qualified(at, facts)
    if not covered(svc, svc.settings.machines[machine], facts):
        wrong.append("no listed executor was tested on this machine")
    return wrong


def as_rules(facts, report):
    """The same answers in the shape that the ring rules module reads."""
    return {
        "machine": facts.machine,
        "lease": facts.lease,
        "evidence": facts.evidence,
        "health": report,
        "rings": {facts.ring["name"]: {k: v for k, v in facts.ring.items() if k != "name"}} if facts.ring else {},
    }


def gates(svc, facts):
    """The proofs that the ring rules ask for, each with its own end."""
    escape = facts.evidence["escape"]
    tested = escape.get("tested")
    return {
        "release": {"passed": facts.release["passed"], "expires": facts.release["expires"]},
        "isolation": {
            "passed": bool(escape.get("passed")),
            "expires": moments.later(tested, seconds=1, days=svc.settings.limits["evidence_days"]) if tested else "1970-01-01T00:00:00Z",
        },
    }


def short(job):
    """A name for a job that fits the ring rules, whatever its own ID looks like."""
    return "j-" + canonical.digest(job)[7:31]


def as_attempt(svc, job, number, machine, profile, approval):
    """One attempt as the ring rules read it. It ends with the approval."""
    record = job["request"]["record"]
    size = sum(len(text.encode()) for text in job["request"].get("inputs", {}).values())
    return {
        "job": short(job["job"]), "name": f"{short(job['job'])}:{number}", "ring": record["ring"],
        "machine": machine, "source": record["source"], "tenant": record.get("tenant"),
        "profile": profile, "data": isolation.data(record["facts"], job["level"]), "expires": approval["expires"],
        "charge": svc.settings.charge["work"], "overhead": svc.settings.charge["overhead"], "size": size,
    }


def holds(rows, machine):
    """The capacity that is taken on a machine, as the ring rules read it."""
    found = []
    for row in rows.all("SELECT * FROM reservations WHERE machine = %s AND released IS NULL ORDER BY job, number", machine):
        found.append({
            "attempt": row["record"]["attempt"] if row["record"] else lost(row), "revision": row["revision"], "charge": list(row["charge"]),
            "status": row["status"], "cancelled": False, "until": row["until"],
        })
    return found


def lost(row):
    """A lost attempt has no record. Only its place counts, on its ring when that is known."""
    return {
        "job": short(row["job"]), "name": f"{short(row['job'])}:{row['number']}", "ring": row["ring"] or "unknown",
        "machine": row["machine"], "source": "unknown", "tenant": None, "profile": "unknown", "data": "restricted",
        "expires": row["until"], "charge": list(row["charge"]), "overhead": [0, 0, 0, 0], "size": 0,
    }


def current(svc, at, job, attempt, machine, facts, *, stop=True):
    """Why current authority does not hold. An empty list means that it does.

    `stop=False` leaves out a requested stop, which alone does not make a result invalid.
    """
    if facts.silent:
        return list(facts.silent)
    wrong = approved(at, job, facts.approval) + leased(at, attempt["machine"], facts.lease)
    if attempt["choice"]:
        wrong += bound(attempt["machine"], attempt["choice"], facts.binding)
    if stop and job["stop"]:
        wrong.append("a stop was requested")
    if facts.ring is None:
        return [*wrong, "the ring is not known"]
    if job["request"]:
        asked = job["request"]["record"]
        wrong += permitted(asked, facts.ring, isolation.data(asked["facts"], job["level"]))
    control = facts.machine["controls"].get(attempt["ring"]) or {}
    if control.get("action") == "stop":
        wrong.append("the owner stopped the ring on this machine")
    if not machine or machine["report"] is None:
        return [*wrong, "the machine has not reported"]
    record = attempt["record"] | {"expires": facts.approval["expires"]}
    hold = hold_of(record, facts, svc)
    said = as_rules(facts, machine["report"])
    # A pause only keeps new work away. With it, the rules would not look at anything else.
    said["machine"] = facts.machine | {"controls": {}}
    decision = rules.ask("dispatch", at, record, said, [hold], gates(svc, facts), revoked=not facts.approval["current"])
    # Capacity, the owner's hours and a busy machine are no question of authority.
    if decision.outcome == "deny":
        wrong.append(f"the ring rules say {decision.reason}")
    return wrong


def hold_of(record, facts, svc, status="running"):
    """This attempt's own reservation alone, for questions that are not about capacity."""
    return {
        "attempt": record, "revision": facts.machine["revision"],
        "charge": [a + b for a, b in zip(record["charge"], record["overhead"])],
        "status": status, "cancelled": False,
        "until": rules.deadline(as_rules(facts, {}), record, gates(svc, facts)),
    }
