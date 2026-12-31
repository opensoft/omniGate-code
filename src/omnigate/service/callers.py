"""What a caller may ask about its own jobs. No name of a machine, worker or program leaves."""

from . import closing, placement
from .answers import Forbid, Unknown

HIDDEN = "this job is not shown to this caller"


def visible(rows, who, job):
    """The job, or the same refusal for a missing one and for somebody else's."""
    row = rows.one("SELECT * FROM jobs WHERE job = %s", job)
    if row and row["scope"] == who["scope"]:
        return row
    if rows.run["recovering"]:
        raise Unknown("the service compares its records after a recovery", job=job, look="status")
    raise Forbid(HIDDEN)


def stop(svc, who, said):
    job = said["job"]
    with svc.store.change() as tx:
        try:
            closing.stop(svc, tx, visible(tx, who, job), who["name"])
        except Unknown as answer:
            # Kept, and applied when the comparison finds this job for this caller.
            tx.conn.execute(
                "INSERT INTO stops (job, scope, who, at) VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                [job, who["scope"], who["name"], tx.at],
            )
            later = answer
        else:
            later = None
    if later:
        raise later
    return status(svc, who, said)


def status(svc, who, said):
    with svc.store.read() as rows:
        job = visible(rows, who, said["job"])
        attempts = rows.all("SELECT * FROM attempts WHERE job = %s ORDER BY number", job["job"])
        result = rows.one("SELECT * FROM results WHERE job = %s AND state = 'verified'", job["job"])
        state = job["ended"] or next((a["state"] for a in attempts if a["state"] != "closed"), "waits")
        why = placement.waiting(rows, job) if state == "waits" else None
        return {
            "class": "accepted", "job": job["job"], "state": state,
            "why": why or ("no machine can take it now" if state == "waits" else None),
            "attempts": len(attempts),
            "stop": {"requested": job["stop"], "confirmed": bool(job["stop"]) and over(rows, job, attempts)},
            "outcome": {
                "verified": bool(result), "exit": result["body"]["exit"] if result else None,
                "recorded": job["recorded"], "use_approved": job["used"],
            },
        }


def over(rows, job, attempts):
    """Whether no work of this job can be left: only a machine's proof shows it, or that nothing started."""
    listed = rows.all("SELECT under, proof FROM listed WHERE job = %s", job["job"])
    if rows.run["recovering"] or any(row["proof"] not in ("ended", "never started") for row in listed):
        return False
    earlier = job["accepted"] <= rows.run["recovered"] or any(a["rebuilt"] for a in attempts)
    if earlier and closing.missing(rows):
        return False  # a journal that nobody has compared may show more
    known = {row["under"] for row in listed}
    return all(
        a["number"] in known if a["rebuilt"] else a["closed"] == "never started" or a["proof"] for a in attempts
    )


def evidence(svc, who, said):
    with svc.store.read() as rows:
        job = visible(rows, who, said["job"])
        found = rows.all("SELECT * FROM results WHERE job = %s ORDER BY id", job["job"])
        # The machine makes up its own names. Only those that the job asked for are shown. Its words
        # about a failure may name what runs there, so a caller hears only that the command failed.
        asked = set(job["request"]["record"].get("evidence", [])) if job["request"] else set()
        return {
            "class": "accepted", "job": job["job"],
            "results": [
                {
                    "attempt": r["number"], "at": r["at"], "state": r["state"], "why": r["reason"], "digest": r["digest"],
                    "output": r["body"].get("output", {}).get("digest"), "exit": r["body"]["exit"], "failed": "failed" in r["body"],
                    "evidence": {k: v for k, v in r["body"]["evidence"].items() if k in asked},
                    "used": r["body"]["used"], "not_measured": r["missing"],
                }
                for r in found
            ],
        }


def receipt(svc, who, said):
    with svc.store.read() as rows:
        row = rows.one("SELECT * FROM receipts WHERE scope = %s AND operation = %s", who["scope"], said["operation"])
        if row:
            return {"class": "accepted", "operation": said["operation"], "receipt": row["answer"]}
        if rows.run["recovering"]:
            raise Unknown("the service compares its records after a recovery", look="status")
        raise Forbid("this receipt is not shown to this caller")


def capabilities(svc, who, said):
    limits = svc.settings.limits
    return {
        "class": "accepted", "mode": svc.settings.mode,
        "operations": ["submit", "status", "stop", "evidence", "receipt", "capabilities"],
        "versions": {"request": ["provisional.omnigate.request.1"], "record": ["provisional.omnigate.job-record.1"]},
        "jobs": ["fixed-command"], "capability_ids": ["fixed-command"], "classes": ["standard"], "levels": [1],
        "limits": {k: limits[k] for k in ("offline_minutes", "run_seconds")},
    }
