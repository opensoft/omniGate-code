"""Only the right person settles what the service cannot decide itself."""

from . import closing
from .answers import Again, Forbid, Refuse
from .ports import Refused, Silent, Stranger


def role(svc, who, job):
    """In which role this person may settle the job. Raises when there is none."""
    if who.get("kind") != "person":
        raise Forbid("an agent or automated client does not decide")
    try:
        record = svc.approval.approval(job)
    except Refused as fault:
        raise Forbid("no approval shows who may decide about this job") from fault
    except (Silent, Stranger) as fault:
        raise Again(f"the approval service cannot be asked now ({fault})") from fault
    people = [by["name"] for by in record["by"] if by["kind"] == "person"]
    if who["name"] in people:
        return {"role": "approver", "approver": who["name"]}
    for deputy in record["deputies"]:
        if deputy["name"] == who["name"] and deputy["for"] in people:
            return {"role": "deputy", "approver": deputy["for"]}
    if not people and who["name"] == svc.settings.owner:
        return {"role": "Foundry owner", "approver": None}
    raise Forbid("this person neither approved the job nor is a named deputy")


def refuse(svc, who, job, kind, answer):
    with svc.store.change() as tx:
        tx.event(kind + " refused", who["name"], job, why=answer.body["reason"])


def attempt(svc, who, said):
    """Close a held attempt, and say whether the job may run again."""
    job, number = said["job"], said["number"]
    try:
        as_role = role(svc, who, job)
    except Forbid as answer:
        refuse(svc, who, job, "decision", answer)
        raise
    with svc.store.change() as tx:
        row = closing.attempt_of(tx, job, number)
        if row is None or row["state"] != "held":
            answer = Refuse("no held attempt with this number exists")
        else:
            answer = None
            proven = row["proof"] if row["clean"] else None
            tx.event(
                "decision", who["name"], job, number, row["machine"],
                again=said["again"], reason=said["reason"], proven=proven, held=row["held"], ending=row["ending"], **as_role,
            )
            closing.close(svc, tx, row, "decided", uncertain=proven is None)
            after = tx.one("SELECT * FROM jobs WHERE job = %s", job)
            if not said["again"]:
                closing.finish(svc, tx, after, "decided")
            elif after["ended"] is None and after["confirm"]:
                tx.set("jobs", {"job": job}, confirm=False)
    if answer:
        raise answer
    return {"class": "accepted", "job": job, "number": number, **as_role}


def go_on(svc, who, said):
    """After a recovery: this job may continue. Everything found is shown before."""
    job = said["job"]
    try:
        as_role = role(svc, who, job)
    except Forbid as answer:
        refuse(svc, who, job, "confirmation", answer)
        raise
    with svc.store.change() as tx:
        row = tx.one("SELECT * FROM jobs WHERE job = %s", job)
        if row is None or not row["confirm"] or tx.run["recovering"]:
            answer = Refuse("no job waits for this confirmation")
        else:
            answer = None
            tx.set("jobs", {"job": job}, confirm=False)
            tx.event("job may continue", who["name"], job, reason=said.get("reason"), **as_role)
    if answer:
        raise answer
    return {"class": "accepted", "job": job, **as_role}


def level(svc, who, said):
    """The Foundry owner decides the level of one job, by the digest of that job."""
    job = said["job"]
    if who.get("kind") != "person" or who["name"] != svc.settings.owner:
        answer = Forbid("only the Foundry owner decides an isolation level")
        refuse(svc, who, job, "level", answer)
        raise answer
    with svc.store.change() as tx:
        row = tx.one("SELECT * FROM jobs WHERE job = %s", job)
        if row is None or row["ended"] or row["level"] or row["digest"] != said["digest"]:
            answer = Refuse("no job with this digest waits for a level")
        else:
            answer = None
            tx.event("level decided", who["name"], job, level=said["level"], digest=said["digest"], reason=said.get("reason"))
            if said["level"] == 1:
                tx.set("jobs", {"job": job}, level=1, waits=None)
            else:
                closing.finish(svc, tx, row, "unsupported")
    if answer:
        raise answer
    return {"class": "accepted", "job": job, "level": said["level"]}


def show(svc, who, said):
    """What the person who decides has to see: the facts, what was lost and what is missing."""
    job = said["job"]
    try:
        role(svc, who, job)
    except Forbid:
        if who.get("kind") != "person" or who["name"] != svc.settings.owner:
            raise
    with svc.store.read() as rows:
        row = rows.one("SELECT * FROM jobs WHERE job = %s", job)
        if row is None:
            raise Refuse("no such job")
        return {
            "class": "accepted", "job": job, "digest": row["digest"], "waits": row["waits"], "stop": row["stop"],
            "confirm": row["confirm"], "ended": row["ended"], "facts": row["request"] and row["request"]["record"]["facts"],
            "attempts": rows.all(
                "SELECT number, machine, state, held, closed, worker, copy, signout, allowed, started, proof, clean, ending, "
                "lists, rebuilt, (a.may_have_started OR allowed IS NOT NULL OR started IS NOT NULL OR EXISTS (SELECT 1 FROM listed l WHERE l.job = a.job "
                "AND l.number = a.number AND l.machine = a.machine AND l.may_have_started)) AS may_have_started "
                "FROM attempts a WHERE job = %s ORDER BY number", job,
            ),
            "listed": rows.all(
                "SELECT number, under, machine, worker, copy, lost, proof, out, may_have_started, ending "
                "FROM listed WHERE job = %s ORDER BY number", job,
            ),
            "results": rows.all("SELECT number, machine, digest, at, state, reason, missing, body FROM results WHERE job = %s ORDER BY id", job),
            "journals_missing": closing.missing(rows),
        }
