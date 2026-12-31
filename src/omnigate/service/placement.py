"""Choose one machine, then store the attempt, its place and its permit in one change."""

from . import authority, canonical, closing, isolation, moments, rules
from .identity import sign
from .ports import Refused, Silent, Stranger
from .ports.pull import GUARANTEES, Pull

NOT_USED = (
    "agent", "model", "provider", "key", "credential", "spending_limit", "sandbox",
    "sandbox_recipe", "clearing_request", "temporary_host_record", "runtime_capability_grant",
    "persona", "behavioral_evidence", "procedure_releases", "context_decisions",
)
ADDED_LATER = ("worker", "worker_version", "worker_copy", "executor", "binding_revision", "sign_out")


def waiting(rows, job):
    """Why this job gets no attempt, whatever the machines say. None when it may get one."""
    if job["ended"] or job["stop"]:
        return "the job has ended"
    if not job["claimed"]:
        return "the approval service has not confirmed the claim"
    if job["confirm"]:
        return "the right person has not confirmed that it may continue after a recovery"
    if job["level"] is None:
        return "the Foundry owner decides its isolation level"
    last = rows.one("SELECT * FROM attempts WHERE job = %s ORDER BY number DESC LIMIT 1", job["job"])
    if last is None:
        return None
    if last["state"] != "closed":
        return "an attempt is open"
    never = last["closed"] == "never started" or (last["proof"] == "never started" and not last["lists"])
    newer = rows.one("SELECT 1 FROM approvals WHERE job = %s AND added > %s", job["job"], last["closing"])
    if not never and not newer:
        return "a further attempt needs a new approval"
    return None


def taken(rows, machine, worker, copy, but=None):
    """Why this worker copy is not free for another attempt. None when it is."""
    row = rows.one("SELECT * FROM taken WHERE worker = %s AND copy = %s AND freed IS NULL", worker, copy)
    if row and (row["job"], row["number"]) != but:
        return "another attempt has this worker copy"
    if rows.one("SELECT 1 FROM listed WHERE worker = %s AND copy = %s AND (proof IS NULL OR out)", worker, copy):
        return "a lost attempt still blocks this worker copy"
    # A machine that lost its journal is out of service too, and may still hold the copy.
    for other in rows.all("SELECT * FROM machines WHERE machine <> %s AND NOT taken_out AND report IS NOT NULL", machine):
        if any((c["worker"], c["copy"]) == (worker, copy) for c in other["report"]["copies"]):
            return "another machine reports this worker copy"
    return None


def condition(svc, at, machine):
    """Why a machine takes no job at all, from its own reports."""
    if machine is None or machine["report"] is None:
        return ["the machine has not reported"]
    wrong = []
    if machine["out"]:
        wrong.append("the machine is out of service")
    if machine["report"].get("not_fit"):
        wrong.append(f"the machine says that it is not fit: {machine['report']['not_fit']}")
    seen = min(machine["report"]["at"], machine["reported"])
    if moments.age(seen, at) > svc.settings.limits["health_seconds"]:
        wrong.append("the health report is too old")
    return wrong


def left(rows, machine, profile):
    """Whether a fitting worker copy is left. The report is only a hint."""
    fitting = {(c["worker"], c["copy"]) for c in machine["report"]["copies"] if c["profile"] == profile}
    unused = [pair for pair in fitting if taken(rows, machine["machine"], *pair) is None]
    choosing = rows.one(
        "SELECT count(*) AS n FROM attempts WHERE machine = %s AND state = 'open' AND choice IS NULL", machine["machine"]
    )["n"]
    return len(unused) > choosing


def ineligible(svc, rows, at, job, name, profile, facts):
    """Every reason why this machine does not get this job now. Returns the ring decision too."""
    machine = rows.one("SELECT * FROM machines WHERE machine = %s", name)
    wrong = condition(svc, at, machine)
    if wrong or facts.silent:
        return wrong + facts.silent, None
    if rows.one("SELECT 1 FROM returned WHERE job = %s AND machine = %s", job["job"], name):
        wrong.append("the job came back from this machine, and nothing has changed there")
    if not left(rows, machine, profile):
        wrong.append("no fitting worker copy is left for this job")
    wrong += authority.approved(at, job, facts.approval) + authority.leased(at, name, facts.lease)
    if facts.ring is None:
        return [*wrong, "the ring is not known"], None
    asked = job["request"]["record"]
    wrong += authority.permitted(asked, facts.ring, isolation.data(asked["facts"], job["level"]))
    wrong += authority.proven(svc, at, name, job, facts)
    record = authority.as_attempt(svc, job, 0, name, profile, facts.approval)
    decision = rules.ask(
        "reserve", at, record, authority.as_rules(facts, machine["report"]), authority.holds(rows, name),
        authority.gates(svc, facts), revoked=not facts.approval["current"],
    )
    if not decision.granted:
        wrong.append(f"the ring rules say {decision.reason}")
    return wrong, record


def options(svc, job):
    """Each machine with each fitting profile, in the order of the settings."""
    skill = job["request"]["record"]["skill"]
    return [(machine, profile) for machine in svc.settings.machines for profile in svc.settings.fits(skill)]


def place(svc):
    """Give each waiting job its attempt, the oldest job first."""
    with svc.store.read() as rows:
        if rows.run["frozen"] or rows.run["recovering"]:
            return
        jobs = [j for j in rows.all("SELECT * FROM jobs WHERE ended IS NULL ORDER BY accepted") if waiting(rows, j) is None]
    for job in jobs:
        why = {}
        for machine, profile in options(svc, job):
            facts = authority.gather(svc, job, machine, job["ring"], profile)
            with svc.store.read() as rows:
                wrong, _ = ineligible(svc, rows, svc.clock.now(), job, machine, profile, facts)
            wrong = wrong or put(svc, job["job"], machine, profile, facts)
            if not wrong:
                break
            why.setdefault(machine, []).extend(r for r in wrong if r not in why.get(machine, []))
        else:
            wait(svc, job, why)


def wait(svc, job, why):
    """An operator sees why. The text is stored only when it is new."""
    text = "; ".join(f"{name}: {', '.join(reasons)}" for name, reasons in why.items()) or "no machine fits"
    if job["waits"] != text:
        with svc.store.change() as tx:
            if tx.one("SELECT ended FROM jobs WHERE job = %s", job["job"])["ended"] is None:
                tx.set("jobs", {"job": job["job"]}, waits=text)
                tx.event("job waits", job=job["job"], why=why)


def put(svc, name, machine, profile, facts):
    """One transaction with every check again on the records as they are now."""
    with svc.store.change() as tx:
        job = tx.one("SELECT * FROM jobs WHERE job = %s", name)
        if tx.run["frozen"] or tx.run["recovering"]:
            return ["launches are frozen"]
        why = waiting(tx, job)
        if why:
            return [why]
        wrong, record = ineligible(svc, tx, tx.at, job, machine, profile, facts)
        if wrong:
            return wrong
        number = tx.one(
            "SELECT coalesce(max(number), 0) + 1 AS next FROM "
            "(SELECT number FROM attempts WHERE job = %s UNION ALL SELECT number FROM listed WHERE job = %s) AS known",
            name, name,
        )["next"]
        record["name"] = f"{record['job']}:{number}"
        report = tx.one("SELECT report FROM machines WHERE machine = %s", machine)["report"]
        said = authority.as_rules(facts, report)
        launcher = {k: svc.settings.launchers[svc.settings.machines[machine]][k] for k in ("name", "version", "digest")}
        tx.add(
            "attempts", job=name, number=number, placed=tx.number, recovery=tx.run["recovery"],
            machine=machine, ring=job["ring"], profile=profile, launcher=launcher, record=record, facts=said,
        )
        tx.add(
            "reservations", job=name, number=number, machine=machine, ring=job["ring"], record={"attempt": record},
            charge=[a + b for a, b in zip(record["charge"], record["overhead"])], status="reserved",
            revision=facts.machine["revision"], until=rules.deadline(said, record, authority.gates(svc, facts)),
        )
        body = permit(svc, tx, job, number, machine, profile, launcher, facts)
        tx.add(
            "permits", permit=body["permit"], job=name, number=number, body=body,
            signature=sign(svc.key, body), expires=body["expires"],
        )
        tx.set("jobs", {"job": name}, waits=None)
        tx.event("attempt placed", None, name, number, machine)
    return []


def permit(svc, tx, job, number, machine, profile, launcher, facts):
    record, limits = job["request"]["record"], svc.settings.limits
    expires = moments.later(tx.at, limits["permit_seconds"])
    start_by = moments.later(expires, limits["start_seconds"])
    return {
        "version": "provisional.omnigate.permit.1",
        "permit": f"p-{canonical.digest([svc.settings.run, tx.run['recovery'], job['job'], number])[7:39]}",
        "mode": svc.settings.mode, "run": svc.settings.run, "recovery": tx.run["recovery"],
        "job": job["job"], "attempt": number, "machine": machine,
        "lease": {"id": facts.lease["lease"], "profile": facts.lease["profile"]},
        "skill": record["skill"], "profile": profile, "policy": svc.settings.policy,
        "ring": job["ring"], "class": record["class"], "level": job["level"],
        "launcher": launcher, "inputs": record.get("inputs", {}),
        "job_digest": job["digest"], "order": canonical.digest(record["order"]), "command": record["command"],
        "issued": tx.at, "expires": expires, "start_by": start_by,
        "run_by": moments.later(start_by, limits["run_seconds"]), "offline_minutes": limits["offline_minutes"],
        "added_later": list(ADDED_LATER), "not_used": list(NOT_USED),
    }


def launcher_for(svc, kind):
    return svc.launchers.get(kind) or Pull()


def fits(launcher, bound):
    """Why the launcher is not the one that the reviewed record binds. None when it is."""
    if any(launcher.get(k) != bound[k] for k in ("name", "version", "digest")):
        return "the launcher has another version or digest than its reviewed record"
    if not launcher.get("available"):
        return "the launcher is not available"
    if set(GUARANTEES) - set(launcher.get("guarantees", [])):
        return "the launcher lacks a guarantee"
    return None


def launch(svc):
    """Hand each placed attempt to its own launcher, once and never again."""
    with svc.store.read() as rows:
        if rows.run["frozen"] or rows.run["recovering"]:
            return
        new = rows.all("SELECT * FROM attempts WHERE state = 'open' AND launched IS NULL ORDER BY placed")
    for attempt in new:
        launcher = launcher_for(svc, svc.settings.machines.get(attempt["machine"]))
        try:
            wrong = fits(launcher.describe(), attempt["launcher"])
        except (Silent, Stranger, Refused) as fault:
            wrong = f"the launcher is not available ({fault})"
        with svc.store.change() as tx:
            attempt = closing.attempt_of(tx, attempt["job"], attempt["number"])
            spot = closing.spot(attempt)
            if attempt["state"] != "open" or attempt["launched"] or tx.run["frozen"] or tx.run["recovering"]:
                continue
            if tx.one("SELECT out FROM machines WHERE machine = %s", spot[2])["out"]:
                wrong = "the machine is out of service"
            elif not closing.place_stands(tx, attempt):
                wrong = "the place on the machine no longer stands"
            if wrong:
                note(tx, "not launched", spot, why=wrong)
                continue
            # Stored first. From here on the request may have left, so it never leaves again.
            tx.set("attempts", closing.key(attempt), launched=tx.at)
            tx.event("launch", None, *spot, launcher=attempt["launcher"]["name"])
        try:
            said = launcher.launch({"job": spot[0], "attempt": spot[1], "machine": spot[2]})
        except (Silent, Stranger, Refused) as fault:
            said = {"no answer": str(fault)}
        with svc.store.change() as tx:
            note(tx, "launcher report", spot, report=said)


def note(tx, kind, spot, **body):
    """An observation, stored when it differs from the last one. It changes nothing else."""
    last = tx.one("SELECT body FROM events WHERE kind = %s AND job = %s AND number = %s ORDER BY id DESC LIMIT 1", kind, *spot[:2])
    if last is None or last["body"] != body:
        tx.event(kind, None, *spot, **body)


def observe(svc):
    """Ask what a launcher saw of an attempt that no machine has redeemed yet."""
    with svc.store.read() as rows:
        silent = [
            a for a in rows.all("SELECT * FROM attempts WHERE state <> 'closed' AND launched IS NOT NULL ORDER BY placed")
            if closing.redeemed(rows, a) is None
        ]
    for attempt in silent:
        try:
            said = launcher_for(svc, svc.settings.machines.get(attempt["machine"])).observe(
                {"job": attempt["job"], "attempt": attempt["number"]}
            )
        except (Silent, Stranger, Refused):
            continue
        if said:
            with svc.store.change() as tx:
                note(tx, "launcher report", closing.spot(attempt), report=said)
