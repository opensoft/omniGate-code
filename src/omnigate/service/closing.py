"""What closes or holds an attempt, and what frees a place and a worker copy.

Three questions stay apart here: whether the attempt closes, whether its place is free and
whether the worker copy is free. Each function works inside a change that its caller began.
"""

from . import canonical, moments, rules


def attempt_of(rows, job, number, machine=None):
    row = rows.one("SELECT * FROM attempts WHERE job = %s AND number = %s", job, number)
    return row if row and machine in (None, row["machine"]) else None


def listed_of(rows, job, number, machine):
    return rows.one("SELECT * FROM listed WHERE job = %s AND number = %s AND machine = %s", job, number, machine)


def redeemed(rows, attempt):
    return rows.one(
        "SELECT r.* FROM redemptions r JOIN permits p USING (permit) WHERE p.job = %s AND p.number = %s",
        attempt["job"], attempt["number"],
    )


def unused(tx, attempt):
    """No input can have left: nothing was redeemed, and no record of it can be lost."""
    return redeemed(tx, attempt) is None and attempt["recovery"] == tx.run["recovery"]


def place_stands(rows, attempt):
    return rows.one(
        "SELECT 1 FROM reservations WHERE job = %s AND number = %s AND machine = %s AND released IS NULL", *spot(attempt)
    ) is not None


def hold(svc, tx, attempt, why, quiet=False):
    """The outcome is uncertain. The alert goes out at once and is repeated later.

    `quiet` is for an answer that is only on its way: then the first alert is the later one.
    """
    if attempt["state"] == "closed":
        return
    if attempt["state"] == "open":
        tx.set(
            "attempts", key(attempt), state="held", held=why,
            alert=moments.later(tx.at, svc.settings.limits["alert_seconds"]),
        )
        tx.event("attempt held", None, *spot(attempt), why=why)
        if not quiet:
            tx.event("alert", None, *spot(attempt), why=why)
    elif attempt["held"] != why:
        tx.set("attempts", key(attempt), held=why)
        tx.event("attempt still held", None, *spot(attempt), why=why)


def key(attempt):
    return {"job": attempt["job"], "number": attempt["number"]}


def spot(attempt):
    return attempt["job"], attempt["number"], attempt["machine"]


def close(svc, tx, attempt, how, **said):
    """Close it, end the job when it cannot go on, and report the end to the factory."""
    attempt = tx.set("attempts", key(attempt), state="closed", held=None, alert=None, closed=how, closing=tx.number)
    tx.event("attempt closed", None, *spot(attempt), how=how, **said)
    if how == "never started":
        release(tx, *spot(attempt), "never started")
    if attempt["signout"]:
        report_end(tx, *spot(attempt), attempt["worker"], attempt["copy"])
    for row in tx.all("SELECT * FROM listed WHERE job = %s AND under = %s", attempt["job"], attempt["number"]):
        # A new key: the factory gets this report also when it once confirmed the same end.
        report_end(tx, *spot(row), row["worker"], row["copy"], f":{row['machine']}:{tx.run['recovery']}")
    job = tx.one("SELECT * FROM jobs WHERE job = %s", attempt["job"])
    if how == "verified":
        finish(svc, tx, job, "verified")
    elif job["stop"]:
        finish(svc, tx, job, "stopped")
    free(tx, attempt["job"], attempt["number"])
    return attempt


def report_end(tx, job, number, machine, worker, copy, more=""):
    """This version brings nothing back that a worker copy learned, so the report names none."""
    body = {"job": job, "number": number, "machine": machine, "worker": worker, "copy": copy, "proposals": []}
    tx.send("factory", "report_end", f"{job}:{number}{more}", body, job, number)


def finish(svc, tx, job, how):
    if job["ended"] or how == "stopped" and tx.run["recovering"]:
        return  # the comparison may still find work of a stopped job
    tx.set("jobs", {"job": job["job"]}, ended=how, waits=None, confirm=False)
    tx.event("job ended", job=job["job"], how=how)
    if job["claimed"]:
        tx.send("approval", "record", job["job"], {"job": job["job"], "outcome": how}, job["job"])


def release(tx, job, number, machine, how):
    """Release a place. A place that was released before stays as it is."""
    done = tx.conn.execute(
        "UPDATE reservations SET released = %s, how = %s "
        "WHERE job = %s AND number = %s AND machine = %s AND released IS NULL RETURNING id",
        [tx.number, how, job, number, machine],
    ).fetchall()
    if done:
        tx.event("place released", None, job, number, machine, how=how)


def reclaimed(tx, attempt):
    """The ring rules agree that ended work without remains gives its place back."""
    record, facts = attempt["record"], attempt["facts"]
    if record is None or facts is None:
        return True  # a lost attempt has no record that they could read
    hold = {
        "attempt": record, "revision": facts["machine"]["revision"],
        "charge": [a + b for a, b in zip(record["charge"], record["overhead"])],
        "status": "running", "cancelled": False, "until": record["expires"],
    }
    said = {"ended": True, "clean": True}
    asked = [rules.question(op, tx.at, record, facts, {}, **said) for op in ("terminate", "reclaim")]
    asked[1]["request"]["operation_id"] = "ask-again"
    return rules.decide(tx.at, facts, [hold], *asked).granted


def free(tx, job, number):
    """A worker copy is free after the close, the factory's word and an end without remains."""
    taken = tx.one("SELECT * FROM taken WHERE job = %s AND number = %s AND freed IS NULL", job, number)
    if not taken or not taken["reported"]:
        return
    attempt = attempt_of(tx, job, number)
    if attempt["state"] != "closed":
        return
    if attempt["closed"] == "never started" or attempt["clean"] or checked_since(tx, attempt):
        tx.set("taken", key(attempt), freed=tx.number)
        tx.event("worker copy free", None, *spot(attempt))
        if attempt["signout"] != "refused":
            # News for the other jobs that this machine returned. This job had the copy itself.
            tx.conn.execute("DELETE FROM returned WHERE machine = %s AND job <> %s", [attempt["machine"], job])


def checked_since(rows, attempt):
    machine = rows.one("SELECT * FROM machines WHERE machine = %s", attempt["machine"])
    return bool(
        machine and not machine["out"] and machine["left_service"] and machine["returned_service"]
        and machine["returned_service"] > machine["left_service"] > attempt["placed"]
    )


def contradicts(proof):
    """It says that the work never started, and also what its command did."""
    return bool(proof) and proof["what"] == "never started" and (
        proof.get("command", "did not run") != "did not run" or "ended_by" in proof or "used" in proof
    )


def genuine(proof):
    """What a machine's proof shows: how the work is over and whether nothing remains.

    None while the machine has not closed the attempt in its journal, because the input may
    still arrive and start the work then. None also when the proof contradicts itself.
    """
    if not proof or not proof["journal_closed"] or contradicts(proof):
        return None
    if proof["what"] == "never started" and proof.get("input_received") is False:
        return "never started", True
    # A machine that received the input and began no work has ended the attempt.
    return "ended", proof.get("nothing_remains") is True


def uncompared(tx, machine):
    """After a recovery, an attempt of this machine that nobody knows here may still be found."""
    row = tx.one("SELECT compared FROM machines WHERE machine = %s", machine)
    return bool(tx.run["recovered"] and row and not row["compared"])


def counted(how):
    """What a machine hears about its proof: whether it counts, and when not, whether it still can."""
    return {"proof": True} if how == "yes" else {"proof": False, "later": how == "later"}


def told_of(proof):
    """What a proof says about the end of the command. It is kept and shown, and it is no outcome."""
    return {name: proof[name] for name in ("ended_by", "command", "used") if name in proof} or None


def doubt(svc, tx, attempt, lost):
    """A machine denied its start and described it too. No later denial counts after that.

    While no input can have left, the service's own records show that nothing started. Then such
    words change nothing, and the permit can still expire unused.
    """
    if lost:
        tx.set("listed", {"job": lost["job"], "number": lost["number"], "machine": lost["machine"]}, may_have_started=True)
    if attempt and not unused(tx, attempt):
        tx.set("attempts", key(attempt), may_have_started=True)
        hold(svc, tx, attempt, "the machine says that the work never started, and also what its command did")


def denied(attempt, lost):
    """Why a proof that the work never started cannot be true, as far as anything here shows."""
    if attempt and attempt["allowed"]:
        return "the service had said to go on with the start"
    if attempt and attempt["started"]:
        return "the machine reported a start before"
    if attempt and attempt["may_have_started"]:
        return "the machine had said what its command did"
    if "ended" in ((attempt or {}).get("proof"), (lost or {}).get("proof")):
        return "the machine had proven that the work ended"
    if lost and lost["may_have_started"]:
        return "the machine's journal or its own words show a start that the database has lost"
    return None


def prove(svc, tx, machine, job, number, proof):
    """Use a machine's own proof for this number on this machine, and for nothing else.

    Returns whether it counts: `yes`, `no`, or `later` while a comparison may still find the attempt.
    """
    shown = genuine(proof)
    attempt = attempt_of(tx, job, number, machine)
    lost = listed_of(tx, job, number, machine)
    if shown is None:
        tx.event("no proof", machine, job, number, machine, proof=proof)
        if contradicts(proof):
            doubt(svc, tx, attempt, lost)
        return "no"
    keep_for_comparison(tx, machine, job, number, proof)
    if attempt is None and lost is None:
        tx.event("proof for an unknown attempt", machine, job, number, machine, proof=proof)
        return "later" if uncompared(tx, machine) else "no"
    how, clean = shown
    why = how == "never started" and denied(attempt, lost)
    if why:
        tx.event("no proof", machine, job, number, machine, proof=proof, why=why)
        if attempt:
            hold(svc, tx, attempt, f"the machine says that the work never started, but {why}, so it may have started")
        return "no"
    ending = told_of(proof)
    tx.event("proof", machine, job, number, machine, what=how, clean=clean, ending=ending)
    if lost:
        spot_ = {"job": job, "number": number, "machine": machine}
        ran = proof.get("command", "did not run") != "did not run"
        lost = tx.set("listed", spot_, ending=lost["ending"] or ending, may_have_started=lost["may_have_started"] or ran)
        if clean and lost["proof"] in (None, "checked"):
            unblocked(tx, tx.set("listed", spot_, proof=how))
    if attempt:
        first = attempt["proof"] or how
        attempt = tx.set(
            "attempts", key(attempt), proof=first, clean=attempt["clean"] or clean, ending=attempt["ending"] or ending,
        )
    if clean and (attempt is None or reclaimed(tx, attempt)):
        release(tx, job, number, machine, how)
    if attempt:
        settled(svc, tx, attempt)
        free(tx, job, number)
    return "yes"


def keep_for_comparison(tx, machine, job, number, proof):
    """A proof that comes after the journal and before the comparison belongs to the journal."""
    row = tx.one("SELECT journal, compared FROM machines WHERE machine = %s", machine)
    if tx.run["recovered"] and row and row["journal"] and not row["compared"]:
        more = [*row["journal"].get("proofs", []), {"job": job, "number": number, "proof": proof}]
        tx.set("machines", {"machine": machine}, journal=row["journal"] | {"proofs": more})


def unblocked(tx, lost):
    """A listed attempt no longer blocks its worker copy. That is news for the jobs that came back."""
    if lost["worker"] and lost["proof"] and not lost["out"]:
        tx.conn.execute("DELETE FROM returned WHERE machine = %s AND job <> %s", [lost["machine"], lost["job"]])


def missing(rows):
    """The machines whose journal was not compared since the last recovery, or was lost before that."""
    if not rows.run["recovered"]:
        return []
    return [row["machine"] for row in rows.all("SELECT machine FROM machines WHERE NOT compared OR lost ORDER BY machine")]


def settled(svc, tx, attempt):
    """After a proof or a refused result: does the attempt close, or is it held?"""
    if attempt["state"] == "closed" or attempt["lists"]:
        return
    if attempt["proof"] == "never started":
        close(svc, tx, attempt, "never started")
        return
    waits = tx.one("SELECT 1 FROM results WHERE job = %s AND number = %s AND state = 'waiting'", *key(attempt).values())
    job = tx.one("SELECT * FROM jobs WHERE job = %s", attempt["job"])
    if job["stop"] and attempt["proof"] and not waits:
        close(svc, tx, attempt, "stopped")
    elif attempt["proof"] and not waits:
        hold(svc, tx, attempt, "the work has ended and no result is verified")


def stop(svc, tx, job, who):
    """Record the request once. It ends the job as soon as no work can be left."""
    if job["stop"] is None:
        job = tx.set("jobs", {"job": job["job"]}, stop=tx.at)
        tx.event("stop requested", who, job["job"])
    if job["ended"]:
        return
    attempt = tx.one("SELECT * FROM attempts WHERE job = %s AND state <> 'closed'", job["job"])
    if attempt is None:
        finish(svc, tx, job, "stopped")
    elif attempt["proof"] or attempt["lists"]:
        settled(svc, tx, attempt)
    elif redeemed(tx, attempt) or attempt["signout"] == "given":
        return  # the machine hears it at its next contact
    elif unused(tx, attempt):
        close(svc, tx, attempt, "never started")
    else:
        hold(svc, tx, attempt, "it was stopped, and its permit is from before a recovery")


def turned_down(tx, attempt, why):
    """The job does not go back to this machine until something there has changed."""
    machine = tx.one("SELECT * FROM machines WHERE machine = %s", attempt["machine"])
    tx.conn.execute(
        "INSERT INTO returned (job, machine, why, copies) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (job, machine) DO UPDATE SET why = excluded.why, copies = excluded.copies",
        [attempt["job"], attempt["machine"], why, copies(machine)],
    )


def copies(machine):
    report = machine and machine["report"]
    return canonical.digest(sorted(report["copies"], key=canonical.write)) if report else ""


def timers(svc):
    """Everything that follows from time alone."""
    now = svc.clock.now()
    with svc.store.read() as rows:
        late = [a for a in rows.all("SELECT * FROM attempts WHERE state <> 'closed' ORDER BY placed") if due(svc, rows, now, a)]
    for row in late:
        with svc.store.change() as tx:
            attempt = attempt_of(tx, row["job"], row["number"])
            why = attempt["state"] != "closed" and due(svc, tx, tx.at, attempt)
            if why == "alert":
                tx.set("attempts", key(attempt), alert=moments.later(tx.at, svc.settings.limits["alert_seconds"]))
                tx.event("alert", None, *spot(attempt), why=attempt["held"])
            elif why == "expired":
                close(svc, tx, attempt, "never started")
            elif why:
                hold(svc, tx, attempt, why)


def due(svc, rows, now, attempt):
    """What time has done to an attempt: a reason to hold it, or one of two words."""
    if attempt["state"] == "held":
        return "alert" if attempt["alert"] and attempt["alert"] <= now else None
    permit = rows.one("SELECT * FROM permits WHERE job = %s AND number = %s", attempt["job"], attempt["number"])
    used = redeemed(rows, attempt)
    if not used:
        if permit["expires"] > now:
            return None
        return "expired" if attempt["recovery"] == rows.run["recovery"] else "its permit is from before a recovery"
    if not attempt["started"] and permit["body"]["start_by"] <= now:
        return "the start deadline passed with no report of a start"
    if not attempt["proof"] and permit["body"]["run_by"] <= now:
        return "the run deadline passed with no proven end"
    seen = max(used["at"], (rows.one("SELECT contact FROM machines WHERE machine = %s", attempt["machine"]) or {}).get("contact") or "")
    if moments.age(seen, now) >= svc.settings.limits["offline_minutes"] * 60:
        return "the machine does not answer"
    return None
