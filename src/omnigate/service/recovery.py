"""After a recovery: find what the database has lost, and hold every job that it concerns.

The machines' journals, the claims at the approval service and the open sign-outs at the
factory are compared with the records. Nothing found here starts, closes or verifies work.
"""

from . import closing
from .answers import Refuse
from .ports import Refused, Silent, Stranger

# What a journal says that a machine did, and how the records show the same step.
STEPS = {
    "choice accepted": lambda rows, a: a["choice"] is not None,
    "input received": lambda rows, a: closing.redeemed(rows, a) is not None,
    "start allowed": lambda rows, a: a["allowed"] is not None,
    "start reported": lambda rows, a: a["started"] is not None,
    "result reported": lambda rows, a: rows.one(
        "SELECT 1 FROM results WHERE job = %s AND number = %s AND machine = %s", *closing.spot(a)
    ) is not None,
    "end reported": lambda rows, a: a["proof"] is not None,
}

# Any of these shows that the command may have started.
STARTED = {"start allowed", "start reported", "result reported"}


def compare(svc):
    """One pass. It does nothing while a part is silent, and repeating it changes nothing."""
    with svc.store.read() as rows:
        journals = rows.all("SELECT 1 FROM machines WHERE journal IS NOT NULL AND NOT compared")
        during = rows.run["recovering"]
        if not rows.run["recovered"] or not (journals or during and not rows.run["compared"]):
            return
    try:
        claims, signouts = svc.approval.claims(), svc.factory.open()
    except (Silent, Stranger, Refused):
        return
    with svc.store.change() as tx:
        for claim in claims if during else []:
            claimed(tx, claim)
        proven = []
        for row in tx.all("SELECT * FROM machines WHERE journal IS NOT NULL AND NOT compared ORDER BY machine"):
            for entry in row["journal"].get("entries", []):
                worked(svc, tx, row["machine"], entry)
                proven += [(row["machine"], entry)] if entry.get("proof") else []
            proven += [(row["machine"], later) for later in row["journal"].get("proofs", [])]
            tx.set("machines", {"machine": row["machine"]}, compared=True)
            tx.event("journal compared", machine=row["machine"], lost=bool(row["journal"].get("lost")))
        # Later on, a sign-out that is on its way would look like a lost one.
        for signout in signouts if during else []:
            signed_out(svc, tx, signout)
        # Proofs come last. An attempt that has to list lost ones may not close before.
        for machine, entry in proven:
            closing.prove(svc, tx, machine, entry["job"], entry["number"], entry["proof"])
        shown = {(s["job"], s["number"], s["machine"]) for s in signouts}
        for row in tx.all("SELECT * FROM listed WHERE out"):
            if (row["job"], row["number"], row["machine"]) not in shown:
                closing.unblocked(
                    tx, tx.set("listed", {"job": row["job"], "number": row["number"], "machine": row["machine"]}, out=False)
                )
        for row in tx.all("SELECT * FROM stops ORDER BY at"):
            job = tx.one("SELECT * FROM jobs WHERE job = %s AND scope = %s", row["job"], row["scope"])
            if job and not job["stop"]:
                closing.stop(svc, tx, job, row["who"])
        if not tx.run["compared"]:
            for job in tx.all("SELECT job FROM jobs WHERE ended IS NULL ORDER BY job"):
                learn(tx, job["job"])
            tx.conn.execute("UPDATE run SET compared = true")
            tx.event("claims and sign-outs compared", claims=len(claims), signouts=len(signouts))
    # At once, so that nobody can give a new approval in between.
    svc.send()


def learn(tx, name):
    """Ask which approval the job has now. Until the answer comes, no approval counts as a new one."""
    tx.send("approval", "approval", f"{name}:{tx.run['recovery']}", {"job": name}, name)


def learned(svc, message, answer):
    """Work that the records have lost may have used this approval, so it is not a new one.

    When the job has none now, a later one is new.
    """
    with svc.store.change() as tx:
        if answer["approval"] is not None:
            tx.conn.execute(
                "INSERT INTO approvals (approval, job, added) VALUES (%s, %s, 0) ON CONFLICT DO NOTHING",
                [answer["approval"], message["job"]],
            )
        return svc.confirm(tx, message, answer)


def claimed(tx, claim):
    """The approval service holds our claim on a job that the database has lost."""
    if tx.one("SELECT 1 FROM jobs WHERE job = %s", claim["job"]):
        return
    job = lost_job(tx, claim["job"], claim.get("scope", ""), claim.get("digest", ""), True)
    holder(tx, job, "a claim shows this job, and the database has lost it")


def lost_job(tx, name, scope="", digest="", held=False):
    tx.event("lost job found", job=name)
    learn(tx, name)
    return tx.add("jobs", job=name, accepted=tx.number, scope=scope, digest=digest, claimed=held)


def holder(tx, job, why, above=0):
    """The one held attempt of a job that lists what was lost. It is made when none is open.

    A made one keeps a number above every number that the comparison shows for the job.
    """
    name = job["job"]
    attempt = tx.one("SELECT * FROM attempts WHERE job = %s AND state <> 'closed'", name)
    if attempt and attempt["rebuilt"] and attempt["number"] <= above:
        tx.event("attempt renumbered", None, name, attempt["number"], now=above + 1)
        attempt = tx.set("attempts", closing.key(attempt), number=above + 1)
    if attempt is None:
        top = tx.one(
            "SELECT coalesce(max(number), 0) AS n FROM (SELECT number FROM attempts WHERE job = %s "
            "UNION ALL SELECT number FROM listed WHERE job = %s) AS known", name, name,
        )["n"]
        attempt = tx.add(
            "attempts", job=name, number=max(top, above) + 1, placed=tx.number, recovery=tx.run["recovery"],
            ring=job["ring"], state="held", held=why, lists=True, rebuilt=True, alert=tx.at,
        )
        tx.event("attempt rebuilt", None, name, attempt["number"], why=why)
    elif not attempt["lists"]:
        attempt = tx.set("attempts", closing.key(attempt), state="held", held=why, lists=True, alert=tx.at)
        tx.event("attempt held", None, *closing.spot(attempt), why=why)
    return attempt


def enlist(svc, tx, name, number, machine, lost, **more):
    """List one lost attempt, or one that lost steps, with its place and its worker copy."""
    if closing.listed_of(tx, name, number, machine):
        return tx.set("listed", {"job": name, "number": number, "machine": machine}, **more) if more else None
    job = tx.one("SELECT * FROM jobs WHERE job = %s", name) or lost_job(tx, name)
    held = holder(tx, job, "the database has lost records of this job", number)
    row = tx.one("SELECT * FROM machines WHERE machine = %s", machine)
    if row is None:
        # The operator has to name it too, and only a check of it can free what it has.
        row = tx.add("machines", machine=machine)
        tx.event("machine added", machine=machine, why="a comparison names it")
    checked = not row["out"] and (row["returned_service"] or 0) > tx.run["recovered"]
    tx.add(
        "listed", job=name, number=number, under=held["number"], machine=machine, lost=lost,
        **({"proof": "checked"} if checked else {}), **more,
    )
    tx.event("lost records found", None, name, number, machine, lost=lost)
    taken = tx.one(
        "SELECT 1 FROM reservations WHERE job = %s AND number = %s AND machine = %s AND released IS NULL", name, number, machine
    )
    # An operator who checked this machine since, or took it away, has freed its places.
    if not (taken or checked or row["taken_out"]):
        charge = svc.settings.charge
        ring = job["ring"]
        tx.add(
            "reservations", job=name, number=number, machine=machine, ring=ring, status="running", revision=0,
            charge=[a + b for a, b in zip(charge["work"], charge["overhead"])], until=tx.at,
        )
    return None


def worked(svc, tx, machine, entry):
    """One entry of a journal against the records."""
    name, number = entry["job"], entry["number"]
    attempt = closing.attempt_of(tx, name, number, machine)
    if attempt is None:
        lost = "the attempt"
    else:
        gone = [step for step in entry["steps"] if not STEPS[step](tx, attempt)]
        lost = ", ".join(gone)
    if lost:
        more = {k: entry[k] for k in ("worker", "copy") if k in entry}
        if STARTED & set(entry["steps"]):
            more["may_have_started"] = True
        enlist(svc, tx, name, number, machine, lost, **more)
        tx.conn.execute(
            "UPDATE reservations SET ring = %s WHERE job = %s AND number = %s AND machine = %s AND released IS NULL AND ring IS NULL",
            [entry["ring"], name, number, machine],
        )


def signed_out(svc, tx, signout):
    """An open sign-out at the factory for an attempt whose record shows none."""
    name, number, machine = signout["job"], signout["number"], signout["machine"]
    attempt = closing.attempt_of(tx, name, number, machine)
    if attempt and attempt["signout"] == "given":
        return
    more = {"worker": signout["worker"], "copy": signout["copy"]}
    listed = closing.listed_of(tx, name, number, machine)
    if listed is None:
        enlist(svc, tx, name, number, machine, "the sign-out", out=True, **more)
    elif listed["worker"] is None:
        enlist(svc, tx, name, number, machine, listed["lost"], **more)


def confirm(svc, who, said):
    """The operator names the state of every machine, and only then the freeze ends."""
    states = said["machines"]
    with svc.store.change() as tx:
        machines = tx.all("SELECT * FROM machines ORDER BY machine")
        answer = None
        if not tx.run["recovering"]:
            answer = Refuse("no recovery waits for a confirmation")
        elif not tx.run["compared"]:
            answer = Refuse("the claims and the sign-outs were not compared yet")
        elif set(states) != {m["machine"] for m in machines}:
            answer = Refuse("the confirmation has to name every machine")
        else:
            for m in machines:
                name, wanted = m["machine"], states[m["machine"]]
                if m["out"] != (wanted == "out of service"):
                    answer = Refuse(f"{name} is not {wanted} in the records")
                elif not m["compared"] and not m["out"]:
                    answer = Refuse(f"the journal of {name} was not compared, and it is in service")
        if answer is None:
            tx.conn.execute("UPDATE machines SET confirmed = true")
            tx.conn.execute("UPDATE run SET recovering = false")
            tx.conn.execute(
                "UPDATE jobs SET confirm = true, waits = 'the right person has to confirm that it may continue' WHERE ended IS NULL"
            )
            tx.event("comparison confirmed", who["name"], machines=states)
            tx.run["recovering"] = False
            for job in tx.all(
                "SELECT * FROM jobs j WHERE stop IS NOT NULL AND ended IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM attempts a WHERE a.job = j.job AND a.state <> 'closed')"
            ):
                closing.finish(svc, tx, job, "stopped")
    if answer:
        raise answer
    return {"class": "accepted"}
