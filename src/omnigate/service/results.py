"""Record every result, and verify one only after every check and the domain's own answer."""

from . import authority, canonical, closing, rules

USE = ("seconds", "cpu_ms", "peak_memory")


def started(svc, who, said):
    """The machine reports its start. A repeat changes nothing."""
    machine, job, number = who["name"], said["job"], said["number"]
    with svc.store.change() as tx:
        attempt = closing.attempt_of(tx, job, number, machine)
        if attempt is None or closing.redeemed(tx, attempt) is None:
            tx.event("start without a release", machine, job, number, machine)
        elif attempt["started"] is None:
            tx.set("attempts", closing.key(attempt), started=tx.at)
            tx.event("start", machine, job, number, machine)
        else:
            tx.event("start reported again", machine, job, number, machine)
    return {"class": "accepted"}


def ended(svc, who, said):
    at = said["attempt"]
    with svc.store.change() as tx:
        how = closing.prove(svc, tx, who["name"], at["job"], at["number"], said["proof"])
    return {"class": "accepted"} | closing.counted(how)


def deliver(svc, who, said):
    """Store the result first. Whether it counts is decided on the stored one."""
    machine, at = who["name"], said["attempt"]
    job, number = at["job"], at["number"]
    body = {k: v for k, v in said.items() if k != "proposals"}
    with svc.store.read() as rows:
        attempt = closing.attempt_of(rows, job, number, machine)
        row = attempt and rows.one("SELECT * FROM jobs WHERE job = %s", job)
    useful = attempt and row["request"] and attempt["state"] != "closed"
    facts = authority.gather(svc, row, machine, attempt["ring"], attempt["profile"], attempt["choice"]) if useful else None
    with svc.store.change() as tx:
        if said.get("proposals"):
            tx.event("proposal came", machine, job, number, machine, count=len(said["proposals"]))
        attempt = closing.attempt_of(tx, job, number, machine)
        state, why = judge(svc, tx, attempt, body, facts)
        missing = [name for name in USE if name not in body["used"]]
        tx.add(
            "results", job=job, number=number, machine=machine, body=body, digest=canonical.digest(body),
            at=tx.at, state=state, reason=why, missing=missing,
        )
        tx.event("result " + state, machine, job, number, machine, why=why)
        if state == "waiting":
            tx.send("domain", "check", f"{job}:{number}", {"job": job, "attempt": number, "result": body}, job, number)
            closing.hold(svc, tx, attempt, "the responsible domain has not answered", quiet=True)
        elif state == "refused":
            closing.hold(svc, tx, attempt, f"the result was refused: {why}")
        proof = {}
        if said.get("proof"):
            proof = closing.counted(closing.prove(svc, tx, machine, job, number, said["proof"]))
        if state == "refused":
            closing.settled(svc, tx, closing.attempt_of(tx, job, number))
    return {"class": "accepted", "result": state} | proof


def judge(svc, tx, attempt, body, facts):
    """Recorded only, refused, or waiting for the responsible domain. And why."""
    if attempt is None:
        return "recorded", "no attempt with this number is known for this machine"
    if tx.run["recovering"]:
        return "recorded", "the service compares its records after a recovery"
    if attempt["lists"] or closing.listed_of(tx, *closing.spot(attempt)):
        return "recorded", "only a decision closes this attempt"
    if attempt["state"] == "closed":
        return "recorded", "the attempt is closed"
    first = tx.one(
        "SELECT * FROM results WHERE job = %s AND number = %s AND state <> 'recorded' ORDER BY id LIMIT 1",
        attempt["job"], attempt["number"],
    )
    if first:
        same = first["digest"] == canonical.digest(body)
        return "recorded", "it repeats an earlier result" if same else "it conflicts with an earlier result"
    job = tx.one("SELECT * FROM jobs WHERE job = %s", attempt["job"])
    if closing.redeemed(tx, attempt) is None:
        return "refused", "no input was released for this attempt"
    wrong = differs(attempt, job["request"]["record"], body)
    if not wrong and facts is None:
        wrong = ["the job is not known well enough"]
    if not wrong and not facts.silent:
        machine = tx.one("SELECT * FROM machines WHERE machine = %s", attempt["machine"])
        wrong = authority.current(svc, tx.at, job, attempt, machine, facts, stop=False) + authority.qualified(tx.at, facts)
    return ("refused", wrong[0]) if wrong else ("waiting", None)


def differs(attempt, record, body):
    """What the result says about itself, against the approved order and the accepted choice."""
    if "output" not in body:
        return ["the command failed and gave no output"]
    order, wrong = record["order"], []
    for name, said, wanted in (
        ("the choice", body["choice"], attempt["choice"]),
        ("the source", body["source"], record["source"]),
        ("the ring", body["ring"], attempt["ring"]),
        ("the profile", body["profile"], attempt["profile"]),
        ("the scope", body["scope"], order["scope"]),
        ("the command", body["command"], record["command"]),
        ("the input", body["inputs"], record.get("inputs", {})),
    ):
        if said != wanted:
            wrong.append(f"{name} is not the approved one")
    if set(body["actions"]) - set(order["actions"]):
        wrong.append("an action was not approved")
    if set(body["addresses"]) - set(order["addresses"]):
        wrong.append("an address was not approved")
    if set(record.get("evidence", [])) - set(body["evidence"]):
        wrong.append("required evidence is missing")
    output = body["output"]
    if "content" in output and canonical.digest(output["content"]) != output["digest"]:
        wrong.append("the output does not have its digest")
    return wrong


def checked(svc, message, answer):
    """The responsible domain has answered. Authority has to hold now, and not only before."""
    if answer["state"] not in ("confirmed", "rejected"):
        return False
    job, number = message["job"], message["number"]
    with svc.store.read() as rows:
        attempt = closing.attempt_of(rows, job, number)
        row = rows.one("SELECT * FROM jobs WHERE job = %s", job)
        if rows.run["recovering"] or row["confirm"]:
            return False
    facts = authority.gather(svc, row, attempt["machine"], attempt["ring"], attempt["profile"], attempt["choice"])
    if facts.silent and answer["state"] == "confirmed":
        return False
    with svc.store.change() as tx:
        attempt = closing.attempt_of(tx, job, number)
        row = tx.one("SELECT * FROM jobs WHERE job = %s", job)
        result = tx.one("SELECT * FROM results WHERE job = %s AND number = %s AND state = 'waiting'", job, number)
        if tx.run["recovering"] or row["confirm"]:
            return False
        if result is None or attempt["state"] == "closed" or attempt["lists"]:
            tx.event("domain answered too late", None, *closing.spot(attempt), answer=answer["state"])
            if result:
                tx.set("results", {"id": result["id"]}, state="recorded", reason="the attempt was closed first")
            return svc.confirm(tx, message, answer)
        why = refused(svc, tx, attempt, row, facts, answer)
        if why == "wait":
            return False
        if why:
            tx.set("results", {"id": result["id"]}, state="refused", reason=why)
            tx.event("result refused", None, *closing.spot(attempt), why=why)
            closing.hold(svc, tx, attempt, f"the result was refused: {why}")
            closing.settled(svc, tx, closing.attempt_of(tx, job, number))
        else:
            tx.set("results", {"id": result["id"]}, state="verified")
            tx.event("result verified", None, *closing.spot(attempt), exit=result["body"]["exit"])
            closing.close(svc, tx, attempt, "verified")
            tx.send("domain", "use", job, {"job": job, "attempt": number, "output": result["body"]["output"]["digest"]}, job)
        return svc.confirm(tx, message, answer)


def refused(svc, tx, attempt, job, facts, answer):
    """Why the result does not count. "wait" while the ring rules only ask for patience."""
    if answer["state"] == "rejected":
        return "the responsible domain rejected it"
    machine = tx.one("SELECT * FROM machines WHERE machine = %s", attempt["machine"])
    wrong = authority.current(svc, tx.at, job, attempt, machine, facts, stop=False) + authority.qualified(tx.at, facts)
    if wrong:
        return wrong[0]
    record = attempt["record"] | {"expires": facts.approval["expires"]}
    gates = authority.gates(svc, facts) | {"result": {"passed": True, "expires": facts.approval["expires"]}}
    decision = rules.ask(
        "accept_result", tx.at, record, authority.as_rules(facts, machine["report"]),
        [authority.hold_of(record, facts, svc)], gates,
    )
    if decision.outcome == "wait":
        closing.hold(svc, tx, attempt, f"the ring rules ask to wait: {decision.reason}", quiet=True)
        return "wait"
    return None if decision.granted else f"the ring rules say {decision.reason}"


def recorded(svc, message, answer):
    """The approval service has recorded the outcome."""
    if answer["recorded"] is not True:
        return False
    with svc.store.change() as tx:
        tx.set("jobs", {"job": message["job"]}, recorded=True)
        tx.event("outcome recorded", job=message["job"])
        return svc.confirm(tx, message, answer)


def used(svc, message, answer):
    """The owning domain has decided about the use of the outcome."""
    with svc.store.change() as tx:
        tx.set("jobs", {"job": message["job"]}, used=answer["approved"])
        tx.event("use decided", job=message["job"], approved=answer["approved"])
        return svc.confirm(tx, message, answer)


def reported(svc, message, answer):
    """The factory has confirmed the end of a sign-out."""
    if answer["confirmed"] is not True:
        return False
    job, number = message["job"], message["number"]
    with svc.store.change() as tx:
        machine = message["body"]["machine"]
        if message["key"] != f"{job}:{number}" and closing.listed_of(tx, job, number, machine):
            closing.unblocked(tx, tx.set("listed", {"job": job, "number": number, "machine": machine}, out=False))
        tx.event("end confirmed", None, job, number, machine)
        if message["key"].endswith(":late"):
            # The factory had this copy signed out until now, whatever the records here said.
            tx.conn.execute("DELETE FROM returned WHERE machine = %s AND job <> %s", [machine, job])
        # A lost attempt on another machine can have the same number. Its report says nothing about this copy.
        if closing.attempt_of(tx, job, number, machine):
            tx.conn.execute("UPDATE taken SET reported = true WHERE job = %s AND number = %s AND freed IS NULL", [job, number])
            closing.free(tx, job, number)
        return svc.confirm(tx, message, answer)

