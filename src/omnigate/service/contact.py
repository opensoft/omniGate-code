"""What a machine hears at each contact: go on, stop, a new signed copy, its next launch."""

from . import authority, closing, moments
from .answers import Refuse
from .choice import confirmed, signed_copy


def health(svc, who, said):
    """Store the report, then judge every attempt that the machine reports or holds here."""
    machine, report = who["name"], said["report"]
    running = {(a["job"], a["number"]) for a in said["attempts"] if a["running"]}
    with svc.store.change() as tx:
        old = tx.one("SELECT * FROM machines WHERE machine = %s", machine)
        # A report that was delayed on its way does not replace a newer one, and none comes from the future.
        early = moments.age(tx.at, report["at"]) > moments.EARLY
        newer = not early and (old["report"] is None or old["report"]["at"] <= report["at"])
        if early:
            tx.event("health report from the future", machine, machine=machine, at=report["at"])
        row = tx.set("machines", {"machine": machine}, contact=tx.at, **({"report": report, "reported": tx.at} if newer else {}))
        tx.conn.execute("DELETE FROM returned WHERE machine = %s AND copies <> %s", [machine, closing.copies(row)])
        send = "journal" if row["journal"] is None and not row["compared"] and tx.run["recovered"] else None
    answers = standing(svc, machine, running)
    return {"class": "accepted", "attempts": answers, "out_of_service": row["out"]} | ({"send": send} if send else {})


def standing(svc, machine, running=frozenset(), but=None):
    """Go on or stop, for each attempt that the machine reports or has here."""
    with svc.store.read() as rows:
        here = {
            (a["job"], a["number"]) for a in rows.all(
                "SELECT * FROM attempts WHERE machine = %s AND state <> 'closed'", machine
            ) if closing.redeemed(rows, a) and not a["proof"]
        }
    return [attend(svc, machine, *spot, spot in running) for spot in sorted(running | here) if spot != but]


def reported(operation, said):
    """What a machine shows as running, beside its health report."""
    if operation == "started":
        return {(said["job"], said["number"])}
    if operation == "journal":
        entries = said.get("entries", [])
        return {(e["job"], e["number"]) for e in entries if "input received" in e["steps"] and not e.get("proof")}
    return set()


def attend(svc, machine, job, number, running):
    """Whether this attempt may go on, as the authority stands now."""
    with svc.store.read() as rows:
        attempt = closing.attempt_of(rows, job, number, machine)
        row = attempt and rows.one("SELECT * FROM jobs WHERE job = %s", job)
        why = halted(rows, svc.clock.now(), machine, attempt, row)
    copy = None
    if why is None:
        facts = authority.gather(svc, row, machine, attempt["ring"], attempt["profile"], attempt["choice"])
        with svc.store.read() as rows:
            state = rows.one("SELECT * FROM machines WHERE machine = %s", machine)
            wrong = authority.current(svc, svc.clock.now(), row, attempt, state, facts)
        why = wrong[0] if wrong else None
        if why is None and attempt["covered"] and near(svc, attempt["covered"]) and confirmed(svc, attempt):
            with svc.store.change() as tx:
                attempt = closing.attempt_of(tx, job, number)
                if halted(tx, tx.at, machine, attempt, row) is None:
                    copy = signed_copy(svc, tx, attempt)
                    tx.event("signed copy sent", None, job, number, machine)
    if why and running:
        with svc.store.change() as tx:
            tx.event("told to stop", None, job, number, machine, why=why)
    answer = {"job": job, "number": number, "do": "stop" if why else "go on"}
    return answer | ({"reason": why} if why else {}) | ({"worker_record": copy} if copy else {})


def near(svc, until):
    """In the second half of its time, a signed copy is about to end."""
    return moments.age(svc.clock.now(), until) < svc.settings.limits["offline_minutes"] * 30


def halted(rows, at, machine, attempt, job):
    """Reasons to stop that the service's own records already show."""
    state = rows.one("SELECT * FROM machines WHERE machine = %s", machine)
    if attempt is None or attempt["state"] == "closed":
        return "no open attempt with this number is known"
    if attempt["lists"] or closing.listed_of(rows, *closing.spot(attempt)):
        return "the attempt lost records in a recovery"
    if state["out"]:
        return "the machine is out of service"
    if job["stop"]:
        return "a stop was requested"
    permit = rows.one("SELECT body FROM permits WHERE job = %s AND number = %s", attempt["job"], attempt["number"])
    if permit is None or closing.redeemed(rows, attempt) is None:
        return "no input was released for this attempt"
    if permit["body"]["run_by"] <= at:
        return "the run deadline has passed"
    return None


def next_launch(svc, who, said):
    """Host pull: the machine asks, and each launch is handed out once."""
    machine = who["name"]
    with svc.store.change() as tx:
        row = tx.one("SELECT * FROM machines WHERE machine = %s", machine)
        if row["out"] or tx.run["frozen"] or tx.run["recovering"]:
            return {"class": "accepted", "launch": None}
        attempt = tx.one(
            "SELECT * FROM attempts WHERE machine = %s AND state = 'open' AND launched IS NOT NULL "
            "AND handed IS NULL AND launcher->>'name' = 'host-pull' AND EXISTS (SELECT 1 FROM reservations r "
            "WHERE r.job = attempts.job AND r.number = attempts.number AND r.released IS NULL) ORDER BY placed LIMIT 1", machine,
        )
        if attempt is None:
            return {"class": "accepted", "launch": None}
        tx.set("attempts", closing.key(attempt), handed=tx.at)
        tx.event("launch handed out", None, *closing.spot(attempt))
        return {"class": "accepted", "launch": {"job": attempt["job"], "attempt": attempt["number"], "machine": machine}}


def permit(svc, who, said):
    """The permit itself. It is useless to every other machine, and nobody else gets it."""
    with svc.store.read() as rows:
        attempt = closing.attempt_of(rows, said["job"], said["number"], who["name"])
        row = attempt and rows.one("SELECT * FROM permits WHERE job = %s AND number = %s", said["job"], said["number"])
        if not row or not attempt["launched"]:
            raise Refuse("no launched attempt with this number is known for this machine")
        if rows.one("SELECT out FROM machines WHERE machine = %s", who["name"])["out"]:
            raise Refuse("the machine is out of service")
        return {"class": "accepted", "permit": {"body": row["body"], "signature": row["signature"]}}


def journal(svc, who, said):
    """Keep what the machine sent. The comparison reads it."""
    machine = who["name"]
    with svc.store.change() as tx:
        row = tx.one("SELECT * FROM machines WHERE machine = %s", machine)
        if said.get("lost"):
            left = {} if row["out"] else {"out": True, "why": "it lost its journal", "left_service": tx.number}
            gone = row["lost"] or not row["compared"]
            tx.set("machines", {"machine": machine}, journal=said, refuses=tx.number, contact=tx.at, lost=gone, **left)
            tx.event("journal lost", machine, machine=machine)
            leave(svc, tx, machine, "it lost its journal")
        elif row["compared"]:
            tx.event("journal sent again", machine, machine=machine)
        else:
            tx.set("machines", {"machine": machine}, journal=said, contact=tx.at)
            tx.event("journal came", machine, machine=machine, entries=len(said["entries"]))
    return {"class": "accepted"}


def leave(svc, tx, machine, why, places=False):
    """No answer from this machine can be waited for any more. Only an operator frees its places."""
    if places:
        for row in tx.all("SELECT * FROM reservations WHERE machine = %s AND released IS NULL", machine):
            closing.release(tx, row["job"], row["number"], machine, "the machine was taken out of service")
    for attempt in tx.all("SELECT * FROM attempts WHERE machine = %s AND state = 'open'", machine):
        if closing.redeemed(tx, attempt):
            closing.hold(svc, tx, attempt, f"its machine is out of service: {why}")

