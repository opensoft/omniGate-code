"""What a machine hears at each contact: go on, stop, a new signed copy, its next launch."""

from . import authority, canonical, choice, closing, moments
from .answers import Refuse
from .choice import confirmed, signed_copy


def health(svc, who, said):
    """Store the report, then judge every attempt that the machine reports or holds here."""
    machine, report = who["name"], said["report"]
    running = {(a["job"], a["number"]) for a in said["attempts"] if a["running"]}
    until = {(a["job"], a["number"]): a["until"] for a in said["attempts"]}
    about = said.get("start") and (said["start"]["job"], said["start"]["number"])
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
    answers = standing(svc, machine, running, about, until)
    answer = {"class": "accepted", "attempts": answers, "out_of_service": row["out"]} | ({"send": send} if send else {})
    return answer | ({"start": last_word(svc, machine, *about, who["mark"])} if about else {})


def standing(svc, machine, running=frozenset(), but=None, until=None):
    """Go on or stop, for each attempt that the machine reports or has here.

    `until` is what a health report says about the end of each signed copy that the machine has.
    """
    with svc.store.read() as rows:
        here = {
            (a["job"], a["number"]) for a in rows.all(
                "SELECT * FROM attempts WHERE machine = %s AND state <> 'closed'", machine
            ) if closing.redeemed(rows, a) and not a["proof"]
        }
    until = until or {}
    return [
        attend(svc, machine, *spot, spot in running, **({"until": until[spot]} if spot in until else {}))
        for spot in sorted(running | here) if spot != but
    ]


def last_word(svc, machine, job, number, mark):
    """Whether a start may go ahead: only while a repeated redemption would release the input again.

    What it says is stored with the attempt first. After that no input is released again, and no
    proof can show that this attempt never started.
    """
    with svc.store.read() as rows:
        attempt = closing.attempt_of(rows, job, number, machine)
        used = attempt and closing.redeemed(rows, attempt)
        row = attempt and rows.one("SELECT * FROM jobs WHERE job = %s", job)
        permit = used and rows.one("SELECT body FROM permits WHERE permit = %s", used["permit"])
    asked = canonical.digest([job, number, mark])
    if used:
        facts = authority.gather(svc, row, machine, attempt["ring"], attempt["profile"], attempt["choice"])
        signout = confirmed(svc, attempt)
    with svc.store.change() as tx:
        why = "no input was released for this attempt"
        if used:
            why, attempt = still(svc, tx, machine, permit["body"], used["nonce"], attempt["choice"], facts, signout)
        if why is None and attempt["allowed"] and attempt["asked"] != asked:
            why = "the service has already said to go on, and the journal has a new line since"
        if why is None and not attempt["allowed"]:
            tx.set("attempts", closing.key(attempt), allowed=tx.at, asked=asked)
        tx.event("told not to start" if why else "start allowed", machine, job, number, machine, why=why)
    return {"job": job, "number": number, "do": "stop" if why else "go on"} | ({"reason": why} if why else {})


def still(svc, tx, machine, body, nonce, chosen, facts, signout):
    """Why a repeated redemption would release nothing now, and the attempt."""
    try:
        attempt, _ = choice.usable(tx, tx.at, machine, body, nonce, chosen, starting=True)
    except Refuse as answer:
        return answer.body["reason"], None
    job = tx.one("SELECT * FROM jobs WHERE job = %s", body["job"])
    wrong = choice.wrong_now(svc, tx, job, attempt, body, chosen, facts, signout)
    if not wrong and signout is None:
        wrong = ["the factory does not say now whether the sign-out stands"]
    return (wrong[0] if wrong else None), attempt


def reported(operation, said):
    """What a machine shows as running, beside its health report."""
    if operation == "started":
        return {(said["job"], said["number"])}
    if operation == "journal":
        entries = said.get("entries", [])
        return {(e["job"], e["number"]) for e in entries if "input received" in e["steps"] and not e.get("proof")}
    return set()


def attend(svc, machine, job, number, running, until=...):
    """Whether this attempt may go on, as the authority stands now.

    A machine that says how long its signed copy holds gets a new one by that, whatever was sent
    before. `None` means that it has no copy.
    """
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
        until = attempt["covered"] if until is ... else until
        if why is None and attempt["covered"] and (until is None or near(svc, until)) and confirmed(svc, attempt):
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
        # A proof in a journal counts only once it is compared, or when the machine sends it by itself.
        waits = closing.uncompared(tx, machine) and any(entry.get("proof") for entry in said.get("entries", []))
    return {"class": "accepted"} | (closing.counted("later") if waits else {})


def leave(svc, tx, machine, why, places=False):
    """No answer from this machine can be waited for any more. Only an operator frees its places."""
    if places:
        for row in tx.all("SELECT * FROM reservations WHERE machine = %s AND released IS NULL", machine):
            closing.release(tx, row["job"], row["number"], machine, "the machine was taken out of service")
    for attempt in tx.all("SELECT * FROM attempts WHERE machine = %s AND state = 'open'", machine):
        if closing.redeemed(tx, attempt):
            closing.hold(svc, tx, attempt, f"its machine is out of service: {why}")

