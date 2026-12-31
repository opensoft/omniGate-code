"""What an operator sees and does. Nothing here approves a job or issues a permit."""

from . import authority, closing, contact, placement
from .answers import Refuse


def freeze(svc, who, said):
    return switch(svc, who, True)


def unfreeze(svc, who, said):
    return switch(svc, who, False)


def switch(svc, who, frozen):
    with svc.store.change() as tx:
        tx.conn.execute("UPDATE run SET frozen = %s", [frozen])
        tx.event("launches frozen" if frozen else "launches allowed", who["name"])
        return {"class": "accepted", "frozen": frozen, "recovering": tx.run["recovering"]}


def restored(svc, who, said):
    """The operator knows of a restore that no number shows."""
    number = svc.recover(f"{who['name']} reported a restored database")
    return {"class": "accepted", "recovery": number}


def allow(svc, who, said):
    """Something outside the machine was corrected, so the job may go there again."""
    with svc.store.change() as tx:
        done = tx.conn.execute(
            "DELETE FROM returned WHERE job = %s AND machine = %s RETURNING job", [said["job"], said["machine"]]
        ).fetchall()
        if done:
            tx.event("returned job allowed", who["name"], said["job"], machine=said["machine"])
    if not done:
        raise Refuse("this job did not come back from this machine")
    return {"class": "accepted"}


def out(svc, who, said):
    """Take a machine out of service. This alone frees the places of a lost machine."""
    machine = said["machine"]
    with svc.store.change() as tx:
        row = tx.one("SELECT * FROM machines WHERE machine = %s", machine)
        if row:
            more = {} if row["out"] else {"left_service": tx.number}
            tx.set("machines", {"machine": machine}, out=True, taken_out=True, why=said["why"], **more)
            tx.event("machine out of service", who["name"], machine=machine, why=said["why"])
            contact.leave(svc, tx, machine, said["why"], places=True)
    if not row:
        raise Refuse("no such machine")
    return {"class": "accepted"}


def back(svc, who, said):
    """Put a machine back after it was checked: nothing runs there and nothing remains."""
    machine, answer = said["machine"], None
    with svc.store.change() as tx:
        row = tx.one("SELECT * FROM machines WHERE machine = %s", machine)
        if row is None or not row["out"]:
            answer = Refuse("no such machine is out of service")
        elif not (said["nothing_runs"] and said["nothing_remains"]):
            answer = Refuse("the check has to show that no earlier work runs there and that nothing of it remains")
        elif tx.run["recovered"] and not row["compared"] and not said.get("journal_lost"):
            answer = Refuse("its journal was not compared since the recovery")
        else:
            gone = row["lost"] or not row["compared"]
            lost = {"refuses": tx.number, "compared": True, "lost": gone} if said.get("journal_lost") else {}
            tx.set("machines", {"machine": machine}, out=False, taken_out=False, why=None, returned_service=tx.number, **lost)
            tx.event("machine back in service", who["name"], machine=machine, journal_lost=bool(said.get("journal_lost")))
            for place in tx.all("SELECT * FROM reservations WHERE machine = %s AND released IS NULL", machine):
                closing.release(tx, place["job"], place["number"], machine, "the machine was checked")
            tx.conn.execute("UPDATE listed SET proof = 'checked' WHERE machine = %s AND proof IS NULL", [machine])
            for lost in tx.all("SELECT * FROM listed WHERE machine = %s", machine):
                closing.unblocked(tx, lost)
            for row in tx.all(
                "SELECT t.job, t.number FROM taken t JOIN attempts a USING (job, number) WHERE a.machine = %s AND t.freed IS NULL",
                machine,
            ):
                closing.free(tx, row["job"], row["number"])
    if answer:
        raise answer
    return {"class": "accepted"}


def look(svc, who, said):
    """Everything that the requirements let an operator see, in one answer."""
    at = svc.clock.now()
    with svc.store.read() as rows:
        machines = rows.all("SELECT * FROM machines ORDER BY machine")
        jobs = rows.all("SELECT * FROM jobs WHERE ended IS NULL ORDER BY accepted")
        seen = {
            "class": "accepted",
            "run": {k: rows.run[k] for k in ("run", "mode", "recovery", "change", "frozen", "recovering", "compared")},
            "machines": [
                {
                    "machine": m["machine"], "kind": svc.settings.machines.get(m["machine"]), "contact": m["contact"],
                    "out_of_service": m["out"], "why": m["why"], "compared": m["compared"], "confirmed": m["confirmed"],
                    "copies": m["report"]["copies"] if m["report"] else [], "excluded": placement.condition(svc, at, m),
                }
                for m in machines
            ],
            "launchers": svc.settings.launchers,
            "waiting": [
                {"job": j["job"], "why": placement.waiting(rows, j) or j["waits"]} for j in jobs
                if not rows.one("SELECT 1 FROM attempts WHERE job = %s AND state <> 'closed'", j["job"])
            ],
            "attempts": rows.all(
                "SELECT job, number, machine, ring, profile, state, held, worker, copy, signout, launched, allowed, started, "
                "proof, ending, lists, rebuilt "
                "FROM attempts WHERE state <> 'closed' ORDER BY placed"
            ),
            "endings": rows.all(
                "SELECT job, number, machine, state, closed, ending FROM attempts WHERE ending IS NOT NULL ORDER BY placed DESC LIMIT 100"
            ),
            "failed": rows.all(
                "SELECT job, number, machine, at, state, body->>'failed' AS why FROM results "
                "WHERE body->>'failed' IS NOT NULL ORDER BY id DESC LIMIT 100"
            ),
            "refused_choices": rows.all(
                "SELECT p.job, p.number, c.choice, c.reason, c.counted, c.at FROM choices c JOIN permits p USING (permit) "
                "WHERE NOT c.accepted ORDER BY c.at"
            ),
            "places": rows.all("SELECT job, number, machine, ring, charge, status FROM reservations WHERE released IS NULL ORDER BY id"),
            "returned": rows.all("SELECT job, machine, why FROM returned ORDER BY job, machine"),
            "listed": rows.all("SELECT * FROM listed ORDER BY job, number"),
            "unconfirmed": rows.all("SELECT part, call, key FROM messages WHERE confirmed IS NULL ORDER BY id"),
            "alerts": rows.all("SELECT at, job, number, machine, body FROM events WHERE kind = 'alert' ORDER BY id DESC LIMIT 100"),
        }
    seen["eligible"] = [
        {"job": job["job"], "machine": machine, "profile": profile, "why_not": reasons(svc, job, machine, profile)}
        for job in jobs if job["request"]
        for machine, profile in placement.options(svc, job)
    ]
    return seen


def reasons(svc, job, machine, profile):
    facts = authority.gather(svc, job, machine, job["ring"], profile)
    with svc.store.read() as rows:
        return placement.ineligible(svc, rows, svc.clock.now(), job, machine, profile, facts)[0]
