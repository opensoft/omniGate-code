"""A machine shows its permit with its choice. This checks both and releases input once.

There is one call for all of it. The machine repeats it with the same one-time value until
it gets the input or is told to stop.
"""

from . import authority, closing, moments, placement, rules
from .answers import Conflict, Forbid, Refuse
from .identity import signed
from .ports import Refused, Silent, Stranger


class Again(Exception):
    """Only something that can still come is missing."""


def redeem(svc, who, said):
    """The answer names what the machine does next: start, ask again, choose again or stop."""
    machine, shown = who["name"], said["permit"]
    if not signed(svc.public, shown["body"], shown["signature"]):
        note(svc, "refused permit", machine, None, None, why="the service did not sign it")
        raise Forbid("this service did not issue the permit", do="stop")
    body, nonce, choice = shown["body"], said["nonce"], said["choice"]
    job, number = body["job"], body["attempt"]
    try:
        with svc.store.read() as rows:
            attempt, _ = usable(rows, svc.clock.now(), machine, body, nonce, choice)
            row = rows.one("SELECT * FROM jobs WHERE job = %s", job)
        proof(svc, machine, body, nonce, said["proof"])
    except Refuse as answer:
        note(svc, "refused permit", machine, job, number, why=answer.body["reason"])
        raise
    except Repeated as earlier:
        return earlier.answer(svc)
    facts = authority.gather(svc, row, machine, attempt["ring"], attempt["profile"], choice)
    # Before the sign-out is given, a "no" would only be old news by the time it counts.
    standing = confirmed(svc, attempt) if attempt["signout"] == "given" else None
    answer = decide(svc, machine, body, nonce, choice, said["proof"], facts, standing)
    if isinstance(answer, Refuse):
        raise answer
    return answer


class Repeated(Exception):
    """This choice was refused before. The machine gets the same answer again."""

    def __init__(self, choice, counted):
        super().__init__()
        self.choice, self.counted = choice, counted

    def answer(self, svc):
        return refusal(svc, self.choice["reason"], self.choice["counted"], self.counted)


def note(svc, kind, machine, job, number, **body):
    with svc.store.change() as tx:
        tx.event(kind, machine, job, number, machine, **body)


def usable(rows, at, machine, body, nonce, choice, starting=False):
    """Whether this machine may use this permit now. Returns the attempt and its redemption.

    `starting` asks for the last word before a start. The start deadline counts then.
    """
    stop = {"do": "stop"}
    if body["machine"] != machine:
        raise Forbid("the permit is for another machine", **stop)
    allowed = (closing.attempt_of(rows, body["job"], body["attempt"], machine) or {}).get("allowed")
    if allowed:
        stop["start_allowed"] = True
    row = rows.one("SELECT * FROM permits WHERE permit = %s", body["permit"])
    if body["recovery"] != rows.run["recovery"]:
        raise Refuse("the permit is from before a recovery", **stop)
    if row is None:
        raise Refuse("the permit is not known", **stop)
    attempt = closing.attempt_of(rows, body["job"], body["attempt"])
    state = rows.one("SELECT * FROM machines WHERE machine = %s", machine)
    if state is None or state["out"]:
        raise Refuse("the machine is out of service", **stop)
    if attempt["placed"] <= state["refuses"]:
        raise Refuse("the permit is from before the machine lost its journal", **stop)
    if rows.run["recovering"]:
        raise Refuse("the service compares its records after a recovery", **stop)
    earlier = rows.one("SELECT * FROM choices WHERE permit = %s AND nonce = %s", body["permit"], nonce)
    if earlier and earlier["choice"] != choice:
        raise Conflict("this one-time value was used with another choice", **stop)
    if earlier and not earlier["accepted"]:
        raise Repeated(earlier, used_up(rows, body["permit"]))
    if attempt["choice"] and not earlier:
        used = closing.redeemed(rows, attempt)
        raise Conflict("the permit was redeemed before" if used else "a choice was accepted before", **stop)
    if attempt["state"] != "open":
        raise Refuse("the attempt is not open", **stop)
    if starting and body["start_by"] <= at:
        raise Refuse("the start deadline has passed", **stop)
    if not starting and row["expires"] <= at:
        raise Refuse("the permit has expired", **stop)
    used = closing.redeemed(rows, attempt)
    if used and attempt["started"]:
        raise Conflict("the machine has already reported a start", **stop)
    if allowed and not starting:
        raise Conflict("the service has already said to go on with this start", **stop)
    return attempt, used


def proof(svc, machine, body, nonce, shown):
    """A fresh proof that names this machine, its lease, this permit and the one-time value."""
    stop = {"do": "stop"}
    if not shown or any(shown.get(k) != v for k, v in (("host", machine), ("permit", body["permit"]), ("nonce", nonce))):
        raise Forbid("the host proof is missing or names something else", **stop)
    try:
        age = moments.age(shown["at"], svc.clock.now())
        real = svc.enrollment.genuine(shown)
    except (KeyError, TypeError, ValueError) as fault:
        raise Forbid("the host proof has no usable time", **stop) from fault
    except (Silent, Stranger, Refused) as fault:
        raise Refuse(f"the host proof cannot be checked ({fault})", **stop) from fault
    if not -moments.EARLY <= age <= svc.settings.limits["proof_seconds"]:
        raise Forbid("the host proof is too old", **stop)
    if not real:
        raise Forbid("the host proof is not genuine", **stop)


def confirmed(svc, attempt):
    """Whether the sign-out still stands. None when the factory does not say."""
    try:
        return svc.factory.confirm(attempt["job"], attempt["number"])
    except (Silent, Stranger, Refused):
        return None


def used_up(rows, permit):
    """How many choices for this permit were refused because of the choice itself."""
    return rows.one("SELECT count(*) AS n FROM choices WHERE permit = %s AND counted", permit)["n"]


def refusal(svc, why, fault, counted):
    """`fault` says whether the choice itself was the cause. Only then does another copy help."""
    left = max(0, svc.settings.limits["choices"] - counted)
    return {"do": "choose again", "class": "refused", "reason": why, "choice_at_fault": fault, "choices_left": left}


def unfit(svc, rows, at, machine, attempt, choice, facts):
    """Why the choice itself does not fit, and which profile, worker or program is at fault."""
    worker = facts.worker
    wrong = authority.bound(machine, choice, facts.binding)
    if worker["profile"] is None:
        wrong.append("the factory does not know this worker")
    elif worker["profile"] != attempt["profile"]:
        wrong.append("the worker has another profile than the permit names")
    if not worker["approved"] or worker["expires"] <= at:
        wrong.append("the factory has not approved this worker for the command")
    busy = placement.taken(rows, machine, choice["worker"], choice["copy"], (attempt["job"], attempt["number"]))
    if busy:
        wrong.append(busy)
    kind = svc.settings.machines[machine]
    executor = authority.program(choice["executor"])
    if executor not in {authority.program(row) for row in svc.settings.executors[kind]}:
        wrong.append("the executor is not listed for this kind of host")
    elif executor not in authority.covered(svc, kind, facts):
        wrong.append("the executor was not tested on this machine or with this profile")
    return wrong


def standing(svc, rows, at, job, attempt, facts, shown=None):
    """Why current authority or the evidence of the machine does not hold. `shown` is its own proof."""
    if facts.silent:
        return list(facts.silent)
    machine = attempt["machine"]
    row = rows.one("SELECT * FROM machines WHERE machine = %s", machine)
    wrong = authority.current(svc, at, job, attempt, row, facts)
    if facts.ring is None:
        return wrong
    wrong += authority.proven(svc, at, machine, job, facts)
    if shown and shown.get("lease") != facts.lease["lease"]:
        wrong.append("the host proof names another lease")
    return wrong


def wrong_now(svc, tx, job, attempt, body, choice, facts, signout, shown=None):
    """Why the input may not be released now, although this machine may use the permit."""
    wrong = standing(svc, tx, tx.at, job, attempt, facts, shown)
    if not wrong:
        wrong = unfit(svc, tx, tx.at, attempt["machine"], attempt, choice, facts)
    if not wrong and facts.lease["profile"] != body["lease"]["profile"]:
        wrong = ["the lease has another profile than the permit"]
    if not wrong and not closing.place_stands(tx, attempt):
        wrong = ["the place on the machine no longer stands"]
    if not wrong and attempt["signout"] == "given" and signout is False:
        wrong = ["the sign-out of the worker copy is not current"]
    return wrong or delivered(svc, tx, attempt, facts)


def decide(svc, machine, body, nonce, choice, shown, facts, signout):
    """Everything again inside one change. The answer leaves after it is stored."""
    with svc.store.change() as tx:
        job, number = body["job"], body["attempt"]
        try:
            attempt, used = usable(tx, tx.at, machine, body, nonce, choice)
        except Refuse as answer:
            tx.event("refused permit", machine, job, number, machine, why=answer.body["reason"])
            return answer
        except Repeated as earlier:
            return earlier.answer(svc)
        row = tx.one("SELECT * FROM jobs WHERE job = %s", job)
        if attempt["choice"] is None:
            return choose(svc, tx, row, attempt, body, nonce, choice, shown, facts)
        wrong = wrong_now(svc, tx, row, attempt, body, choice, facts, signout, shown)
        if wrong:
            tx.event("input refused", machine, job, number, machine, why=wrong)
            return Refuse(wrong[0], do="stop")
        if attempt["signout"] != "given" or signout is None or (tx.run["frozen"] and not used):
            return {"do": "ask again", "class": "waiting"}
        if not used:
            tx.add("redemptions", permit=body["permit"], nonce=nonce, at=tx.at)
            tx.conn.execute(
                "UPDATE reservations SET status = 'running' WHERE job = %s AND number = %s AND released IS NULL", [job, number]
            )
        tx.event("input released", machine, job, number, machine, again=bool(used))
        copy = signed_copy(svc, tx, attempt)
        return {
            "do": "start", "class": "accepted", "permit": body["permit"], "choice": attempt["choice"],
            "command": row["request"]["record"]["command"], "order": row["request"]["record"]["order"],
            "inputs": row["request"].get("inputs", {}), "worker_record": copy,
            # Two values that the result has to name.
            "source": row["request"]["record"]["source"], "evidence": row["request"]["record"].get("evidence", []),
        }


def choose(svc, tx, job, attempt, body, nonce, choice, shown, facts):
    """Accept the choice or refuse it. Only a fault of the choice itself uses one up."""
    machine, permit = attempt["machine"], body["permit"]
    count = used_up(tx, permit)
    most = svc.settings.limits["choices"]
    if count >= most:
        tx.event("choice refused", machine, *closing.key(attempt).values(), machine, why=["no choice is left"])
        return Refuse("no choice is left for this permit", do="stop", choice_at_fault=False)
    if not closing.place_stands(tx, attempt):
        why = "the place on the machine no longer stands"
        tx.event("choice refused", machine, *closing.key(attempt).values(), machine, why=[why])
        return Refuse(why, do="stop", choice_at_fault=False)
    outside = ["launches are frozen"] if tx.run["frozen"] else standing(svc, tx, tx.at, job, attempt, facts, shown)
    wrong = outside or unfit(svc, tx, tx.at, machine, attempt, choice, facts)
    counted = bool(wrong) and not outside
    tx.add(
        "choices", permit=permit, nonce=nonce, choice=choice, accepted=not wrong, counted=counted,
        reason="; ".join(wrong) or None, at=tx.at,
    )
    if wrong:
        tx.event("choice refused", machine, *closing.key(attempt).values(), machine, why=wrong, choice=choice)
        if counted and count + 1 >= most:
            closing.turned_down(tx, attempt, "the machine used up its choices")
        return refusal(svc, "; ".join(wrong), counted, count + counted)
    tx.set("attempts", closing.key(attempt), choice=choice, worker=choice["worker"], copy=choice["copy"], signout="asked")
    tx.add("taken", job=attempt["job"], number=attempt["number"], worker=choice["worker"], copy=choice["copy"])
    tx.send(
        "factory", "sign_out", f"{attempt['job']}:{attempt['number']}",
        {
            "job": attempt["job"], "number": attempt["number"], "machine": machine,
            "worker": choice["worker"], "copy": choice["copy"], "binding": choice["binding"],
        },
        attempt["job"], attempt["number"],
    )
    tx.event("choice accepted", machine, *closing.key(attempt).values(), machine, choice=choice)
    return {"do": "ask again", "class": "waiting"}


def delivered(svc, tx, attempt, facts):
    """The ring rules' own decision on the release of input, with everything else that is taken."""
    report = tx.one("SELECT report FROM machines WHERE machine = %s", attempt["machine"])["report"]
    record = attempt["record"] | {"expires": facts.approval["expires"]}
    others = [h for h in authority.holds(tx, attempt["machine"]) if h["attempt"]["name"] != record["name"]]
    own = authority.hold_of(record, facts, svc, "reserved")
    decision = rules.ask("deliver", tx.at, record, authority.as_rules(facts, report), [*others, own], authority.gates(svc, facts))
    return [] if decision.granted else [f"the ring rules say {decision.reason}"]


def signed_copy(svc, tx, attempt):
    """A short copy of the worker record, which the factory has just confirmed."""
    until = moments.later(tx.at, svc.settings.limits["offline_minutes"] * 60)
    tx.set("attempts", closing.key(attempt), covered=until)
    body = {
        "job": attempt["job"], "attempt": attempt["number"], "machine": attempt["machine"],
        "worker": attempt["worker"], "copy": attempt["copy"], "until": until, "mode": svc.settings.mode,
    }
    return svc.sign(body)


def signed_out(svc, message, answer):
    """The factory has answered. A late sign-out for a closed attempt is only reported back."""
    with svc.store.change() as tx:
        attempt = closing.attempt_of(tx, message["job"], message["number"])
        if answer["state"] not in ("given", "refused"):
            return False
        state = answer["state"]
        if attempt["signout"] == "asked":
            attempt = tx.set("attempts", closing.key(attempt), signout=state)
        tx.event("sign-out " + state, None, *closing.spot(attempt), why=answer.get("reason"))
        if state == "given" and attempt["state"] == "closed":
            # The factory may have confirmed the end before it signed the copy out.
            closing.report_end(tx, *closing.spot(attempt), attempt["worker"], attempt["copy"], ":late")
        if state == "refused" and attempt["state"] != "closed":
            closing.turned_down(tx, attempt, "the factory refused the sign-out")
            if attempt["lists"] or attempt["proof"]:
                pass  # a decision or the machine's own proof counts more
            elif closing.unused(tx, attempt):
                closing.close(svc, tx, attempt, "never started")
            else:
                closing.hold(svc, tx, attempt, "the sign-out was refused, and its permit is from before a recovery")
        return svc.confirm(tx, message, answer)


def give_back(svc, who, said):
    """A machine returns a permit that it cannot use, with its proof that nothing started."""
    machine, shown = who["name"], said["permit"]
    if not signed(svc.public, shown["body"], shown["signature"]):
        raise Forbid("this service did not issue the permit", **closing.counted("no"))
    job, number = shown["body"]["job"], shown["body"]["attempt"]
    with svc.store.change() as tx:
        no = closing.counted("later" if closing.uncompared(tx, machine) else "no")
        attempt = closing.attempt_of(tx, job, number, machine)
        row = tx.one("SELECT 1 FROM permits WHERE permit = %s", shown["body"]["permit"])
        if attempt is None or row is None:
            tx.event("return refused", machine, job, number, machine, why="the permit is not this machine's")
            answer = Forbid("the permit is for another machine or not known", **no)
        elif closing.redeemed(tx, attempt):
            tx.event("return refused", machine, job, number, machine, why="the input was released")
            answer = Refuse("the input was already released", **closing.counted("no"))
        elif (closing.genuine(said["proof"]) or [None])[0] != "never started":
            tx.event("return refused", machine, job, number, machine, why="no proof")
            closing.prove(svc, tx, machine, job, number, said["proof"])     # it counts for nothing, and may hold the attempt
            answer = Refuse("the proof does not show that the work never started and never will", **closing.counted("no"))
        else:
            if attempt["state"] != "closed":
                closing.turned_down(tx, attempt, said.get("why", "the machine returned the permit"))
                tx.event("permit returned", machine, job, number, machine, why=said.get("why"))
            answer = {"class": "accepted"} | closing.counted(closing.prove(svc, tx, machine, job, number, said["proof"]))
    if isinstance(answer, Refuse):
        raise answer
    return answer
